"""命令构造与 RPC 请求/响应配对。

pi 只接受固定命令集（PRD §7.2）：``prompt`` / ``steer`` / ``abort`` /
``get_messages`` / ``new_session`` / ``switch_session`` / ``compact``；
权限卡片回传走 ``extension_ui_response``。
"""

from __future__ import annotations

import struct
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..errors import ErrorCode, PimacError

MAX_IMAGE_EDGE = 2048
MAX_IMAGE_BYTES = 4 * 1024 * 1024


def new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex
    return f"{prefix}{token}" if prefix else token


def build_prompt(text: str, images: list[dict[str, Any]] | None = None, *, request_id: str | None = None) -> dict[str, Any]:
    # 字段名必须是 ``message``：pi 0.74 的 RPC 协议里 prompt 命令是
    # ``{type:"prompt", message:string, images?, streamingBehavior?}``，收到不带
    # ``message`` 的 prompt 会当空内容处理。早期实现发的是 ``text``，只有 fake_pi
    # 认（fake_pi 自己按 text 解析），真实 pi 从未联调过。
    payload: dict[str, Any] = {"type": "prompt", "id": request_id or new_id("prompt-"), "message": text}
    if images:
        payload["images"] = images
    return payload


def build_steer(text: str, images: list[dict[str, Any]] | None = None, *, request_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "steer", "id": request_id or new_id("steer-"), "message": text}
    if images:
        payload["images"] = images
    return payload


def build_abort(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "abort", "id": request_id or new_id("abort-")}


def build_get_messages(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "get_messages", "id": request_id or new_id("messages-")}


def build_new_session(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "new_session", "id": request_id or new_id("newsession-")}


def build_switch_session(session_path: str, *, request_id: str | None = None) -> dict[str, Any]:
    # 真实 pi 的 switch_session 读 sessionPath（会话 .jsonl 绝对路径），传 sessionId 会抛
    # "Cannot read properties of undefined (reading 'startsWith')"；sessionId → path 的解析在
    # ProjectRuntime.switch_session 里通过 SessionStore 完成。
    return {"type": "switch_session", "id": request_id or new_id("switch-"), "sessionPath": session_path}


def build_compact(instructions: str | None = None, *, request_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "compact", "id": request_id or new_id("compact-")}
    if instructions:
        payload["customInstructions"] = instructions
    return payload


# ---- 控制面命令（模型 / 思考等级 / 会话命名 / 导出 / 统计）----------------
#: pi 的 ThinkingLevel 全集（``pi --thinking`` 同源）。
THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh")


def build_get_state(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "get_state", "id": request_id or new_id("state-")}


def build_get_available_models(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "get_available_models", "id": request_id or new_id("models-")}


def build_set_model(provider: str, model_id: str, *, request_id: str | None = None) -> dict[str, Any]:
    if not provider or not model_id:
        raise PimacError(ErrorCode.BAD_REQUEST, "切换模型需要 provider 与 modelId。")
    return {
        "type": "set_model",
        "id": request_id or new_id("setmodel-"),
        "provider": provider,
        "modelId": model_id,
    }


def build_cycle_model(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "cycle_model", "id": request_id or new_id("cyclemodel-")}


def build_set_thinking_level(level: str, *, request_id: str | None = None) -> dict[str, Any]:
    if level not in THINKING_LEVELS:
        raise PimacError(
            ErrorCode.BAD_REQUEST,
            f"未知的思考等级：{level}（可选：{'/'.join(THINKING_LEVELS)}）。",
            details={"level": level},
        )
    return {"type": "set_thinking_level", "id": request_id or new_id("setthinking-"), "level": level}


def build_cycle_thinking_level(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "cycle_thinking_level", "id": request_id or new_id("cyclethinking-")}


def build_set_session_name(name: str, *, request_id: str | None = None) -> dict[str, Any]:
    if not name.strip():
        raise PimacError(ErrorCode.BAD_REQUEST, "会话名称不能为空。")
    return {"type": "set_session_name", "id": request_id or new_id("setname-"), "name": name}


def build_export_html(output_path: str | None = None, *, request_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "export_html", "id": request_id or new_id("export-")}
    if output_path:
        payload["outputPath"] = output_path
    return payload


def build_get_session_stats(*, request_id: str | None = None) -> dict[str, Any]:
    return {"type": "get_session_stats", "id": request_id or new_id("stats-")}


def build_fork(entry_id: str, *, request_id: str | None = None) -> dict[str, Any]:
    """从指定条目分叉出**新**会话（pi ``fork`` 会切换当前会话）。"""
    if not entry_id.strip():
        raise PimacError(ErrorCode.BAD_REQUEST, "必须提供 entryId。")
    return {"type": "fork", "id": request_id or new_id("fork-"), "entryId": entry_id}


def build_clone(*, request_id: str | None = None) -> dict[str, Any]:
    """克隆当前会话（等价于对当前叶子条目 ``fork``，位置 ``at``）。"""
    return {"type": "clone", "id": request_id or new_id("clone-")}


def build_get_fork_messages(*, request_id: str | None = None) -> dict[str, Any]:
    """列出可作为分叉起点的用户消息（pi ``get_fork_messages``）。"""
    return {"type": "get_fork_messages", "id": request_id or new_id("forkmsg-")}


def build_ui_response(permission_id: str, decision: Mapping[str, Any], *, request_id: str | None = None) -> dict[str, Any]:
    return {
        "type": "extension_ui_response",
        "id": request_id or new_id("uiresp-"),
        "permissionId": permission_id,
        "answer": dict(decision),
    }


RESPONSE_TYPES = {"result", "response", "reply", "ack"}
EVENT_TYPES = {
    "agent_start",
    # agent_settled 是 fake_pi 的收尾事件；真实 pi 0.74 的末尾是 turn_end → agent_end。
    # 两种都要算事件，否则 is_response 会把它们当响应去唤醒等待者。
    "agent_settled",
    "agent_end",
    "message_update",
    "message_start",
    "message_end",
    "tool_execution_start",
    "tool_execution_update",
    "tool_execution_end",
    "extension_ui_request",
    "session_created",
    "session_switched",
}


def is_response(message: Mapping[str, Any]) -> bool:
    msg_type = str(message.get("type", ""))
    if msg_type in EVENT_TYPES:
        return False
    if msg_type == "error" and "id" in message:
        return True
    return msg_type in RESPONSE_TYPES or msg_type.endswith("_result") or "result" in message


# ---- 图片尺寸探测（不依赖第三方库）--------------------------------------
def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in {0xD8, 0xD9}:
            index += 2
            continue
        length = struct.unpack(">H", data[index + 2 : index + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in {0xC4, 0xC8, 0xCC}:
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            return int(width), int(height)
        index += 2 + length
    return None


def image_dimensions(data: bytes) -> tuple[int, int] | None:
    return _png_size(data) or _jpeg_size(data)


def prepare_images(images: list[dict[str, Any]] | None) -> dict[str, Any]:
    """校验图片：单张 ≤4MB；超过 2048px 时尽量缩放（有 Pillow 则缩，否则标记待缩放）。"""
    if not images:
        return {"images": [], "warnings": []}
    prepared: list[dict[str, Any]] = []
    warnings: list[str] = []
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            raise PimacError(ErrorCode.BAD_REQUEST, "images 必须是对象数组。")
        data_b64 = image.get("data") or image.get("base64") or ""
        if len(data_b64) * 3 // 4 > MAX_IMAGE_BYTES:
            raise PimacError(
                ErrorCode.FILE_TOO_LARGE,
                f"第 {index + 1} 张图片超过 4MB 上限。",
                details={"index": index},
            )
        prepared.append(
            {
                "mime": image.get("mime") or image.get("mediaType") or "image/png",
                "data": data_b64,
                **({"name": image["name"]} if image.get("name") else {}),
            }
        )
        if image.get("width") and image.get("height"):
            if max(int(image["width"]), int(image["height"])) > MAX_IMAGE_EDGE:
                warnings.append(f"第 {index + 1} 张图片超过 {MAX_IMAGE_EDGE}px，客户端应先行缩放。")
    return {"images": prepared, "warnings": warnings}


@dataclass(slots=True)
class _Pending:
    event: threading.Event
    response: dict[str, Any] | None = None
    created_at: float = 0.0


class RpcClient:
    """基于 id 的请求/响应配对，带超时。"""

    def __init__(self, send: Callable[[dict[str, Any]], None], *, timeout: float = 30.0) -> None:
        self._send = send
        self._timeout = timeout
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.RLock()

    @property
    def timeout(self) -> float:
        return self._timeout

    def request(self, payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        request_id = str(payload.get("id") or new_id())
        payload["id"] = request_id
        waiter = _Pending(event=threading.Event(), created_at=time.monotonic())
        with self._lock:
            self._pending[request_id] = waiter
        try:
            self._send(payload)
            wait_for = self._timeout if timeout is None else timeout
            if not waiter.event.wait(wait_for):
                raise PimacError(
                    ErrorCode.RPC_TIMEOUT,
                    f"pi 在 {wait_for:.0f}s 内没有响应请求 {request_id}。",
                    details={"id": request_id, "type": payload.get("type")},
                    retryable=True,
                )
            response = waiter.response or {}
            # 真实 pi 的命令拒绝走 {"type":"response","success":false,"error":"..."}，
            # 不是 type=error；只看 type 会把失败当成功（例如不存在的模型、空会话 export_html）。
            if str(response.get("type")) == "error" or response.get("success") is False:
                error = response.get("error")
                if isinstance(error, Mapping):
                    message = str(error.get("message") or "pi 返回错误。")
                    details = dict(error)
                else:
                    message = str(error or "pi 返回错误。")
                    details = {"raw": error}
                raise PimacError(ErrorCode.RPC_PARSE_ERROR, message, details=details)
            return response
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def fire(self, payload: dict[str, Any]) -> str:
        """只发送、不等响应（prompt / steer / abort 这类长任务）。"""
        request_id = str(payload.get("id") or new_id())
        payload["id"] = request_id
        self._send(payload)
        return request_id

    def handle(self, message: Mapping[str, Any]) -> bool:
        """若该消息是某个等待中的响应，唤醒对应请求并返回 True。"""
        if not is_response(message):
            return False
        request_id = message.get("id")
        if request_id is None:
            return False
        with self._lock:
            waiter = self._pending.get(str(request_id))
        if waiter is None:
            return False
        waiter.response = dict(message)
        waiter.event.set()
        return True

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def fail_all(self, code: ErrorCode, message: str) -> None:
        with self._lock:
            waiters = list(self._pending.values())
        for waiter in waiters:
            waiter.response = {"type": "error", "error": {"code": code.value, "message": message}}
            waiter.event.set()
