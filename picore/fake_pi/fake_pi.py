#!/usr/bin/env python3
"""``fake_pi`` —— ``pi --mode rpc`` 的测试替身（不依赖任何第三方库）。

它只做一件事：把真实 pi 的 JSONL 协议行为"按可预测的方式演一遍"，让 PiCore 的
进程管理、半行解析、事件归一化、流式合批、权限配对、会话落盘都能被确定性测试。

命令行（与真 pi 一致）::

    fake_pi.py --mode rpc
    fake_pi.py --version

环境变量（全部可选）::

    FAKE_PI_MODE=normal|crash|no_ready|garbage|exit_mid_turn|flood|hang_turn
    FAKE_PI_SESSION_DIR=<目录>     会话 .jsonl 落盘目录（默认 <cwd>/.fake-pi-sessions）
    FAKE_PI_READY_DELAY=<秒>       就绪前等待（默认 0）
    FAKE_PI_DELTA_DELAY=<秒>       每个流式片段之间等待（默认 0.002）
    FAKE_PI_UI_TIMEOUT=<秒>        等权限回答的超时（默认 5）
    FAKE_PI_UI_METHOD=select|confirm|input|editor   强制对话框类型
    FAKE_PI_NO_UI=1                不弹对话框（直接跑完 turn）
    FAKE_PI_DELTA_COUNT=<n>        流式片段数量（默认 12）
    FAKE_PI_TOOL_COMMAND=<字符串>  工具调用里的命令原文（默认 ``rm -rf dist``）
    FAKE_PI_VERSION=<字符串>       --version 输出

协议要点（与 PiCore 侧保持一致）：
- 首条合法 JSON 行即"就绪"，正常路径第一条是 ``{"type": "agent_ready"}``；
- 请求带 ``id``，响应 ``{"type": "result", "id": ..., "result": {...}}``；
- ``prompt`` 是长任务：先回 result，再异步推事件，最终以 ``agent_settled`` 收尾；
- ``extension_ui_request`` 发出后等 ``extension_ui_response``（带 permissionId）。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

VERSION = os.environ.get("FAKE_PI_VERSION", "fake-pi 1.0.0 (pi --mode rpc emulator)")

DELTA_TEMPLATE = [
    "好的，",
    "我先看一下",
    "仓库的当前状态，",
    "然后给出",
    "最小改动方案。",
    "这里需要",
    "确认一下",
    "删除操作的影响范围，",
    "确认后我会",
    "继续执行",
    "并汇报结果。",
    "全部完成。",
]

DEFAULT_OPTIONS = [
    {"value": "allow_once", "label": "允许一次"},
    {"value": "allow_always", "label": "始终允许"},
    {"value": "deny", "label": "拒绝"},
]


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _message_text(record: dict[str, Any]) -> str:
    """条目里的可见文本（消息取 content，非消息取 type 名）。"""
    content = record.get("content")
    if isinstance(content, str):
        return content[:400]
    if isinstance(content, list):
        chunks = [str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        return " ".join(chunks)[:400]
    return str(record.get("type") or "")


class FakePi:
    def __init__(self, *, session_dir: Path) -> None:
        self.session_dir = session_dir
        self.mode = os.environ.get("FAKE_PI_MODE", "normal")
        self.delta_delay = _env_float("FAKE_PI_DELTA_DELAY", 0.002)
        self.ui_timeout = _env_float("FAKE_PI_UI_TIMEOUT", 5.0)
        self.delta_count = max(1, _env_int("FAKE_PI_DELTA_COUNT", len(DELTA_TEMPLATE)))
        self.tool_command = os.environ.get("FAKE_PI_TOOL_COMMAND", "rm -rf dist")
        self.forced_ui = os.environ.get("FAKE_PI_UI_METHOD", "").strip() or None
        self.no_ui = os.environ.get("FAKE_PI_NO_UI", "") not in {"", "0", "false"}

        self._write_lock = threading.Lock()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._answers: dict[str, dict[str, Any]] = {}
        self._waiters: dict[str, threading.Event] = {}
        self._busy = False
        self.session_id = uuid.uuid4().hex
        self.messages: list[dict[str, Any]] = []
        # 条目树指针：真实 pi 的 .jsonl 每行带 id/parentId，fake 也照此落盘，
        # 这样 PiCore 的 read_tree / fork / clone 才有可验证的输入。
        self._last_entry_id: str | None = None
        self.turn_thread: threading.Thread | None = None
        # 控制面状态：与真实 pi 的 get_state / set_* 行为保持一致的最小实现
        self.session_name: str | None = None
        self.models: list[dict[str, Any]] = [
            {"id": "fake-model", "provider": "fake", "name": "Fake Model"},
            {"id": "fake-model-2", "provider": "fake", "name": "Fake Model 2"},
        ]
        self.model: dict[str, Any] = dict(self.models[0])
        self.thinking_levels = ["off", "minimal", "low", "medium", "high", "xhigh"]
        self.thinking_level = "off"

    # ---- 输出 -----------------------------------------------------------
    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        with self._write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def log(self, message: str) -> None:
        sys.stderr.write(f"[fake_pi] {message}\n")
        sys.stderr.flush()

    # ---- 会话落盘 -------------------------------------------------------
    def _session_path(self) -> Path:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        return self.session_dir / f"{self.session_id}.jsonl"

    def _append_session(self, record: dict[str, Any]) -> None:
        self._write_records(self._session_path(), [record])

    def _write_records(self, path: Path, records: list[dict[str, Any]]) -> None:
        """按真实 pi 的形状落盘：头行无 id，其余行补 ``id`` / ``parentId``。"""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                for record in records:
                    if record.get("type") != "session" and not record.get("id"):
                        record["id"] = uuid.uuid4().hex[:8]
                        record["parentId"] = self._last_entry_id
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    if record.get("type") != "session":
                        self._last_entry_id = record["id"]
        except OSError as exc:  # 落盘失败不影响协议流，仅告警
            self.log(f"session write failed: {exc}")

    def _init_session(self, *, title: str | None = None) -> None:
        self._last_entry_id = None
        self._append_session(
            {
                "type": "session",
                "sessionId": self.session_id,
                "cwd": os.getcwd(),
                "title": title or f"fake session {self.session_id[:8]}",
                "createdAt": time.time(),
                "piVersion": VERSION,
            }
        )

    # ---- 主循环 ---------------------------------------------------------
    def run(self) -> int:
        if self.mode == "crash":
            self.log("crash mode: exiting before ready")
            return 3
        if self.mode == "garbage":
            # 半行 + 非法 JSON + 合法行，检验 PiCore 的解析容错
            with self._write_lock:
                sys.stdout.write('{"type": "agent_ready"')  # 半行，暂不换行
                sys.stdout.flush()
            time.sleep(0.02)
            with self._write_lock:
                sys.stdout.write("}\n")
                sys.stdout.write("not-json-at-all\n")
                sys.stdout.flush()

        ready_delay = _env_float("FAKE_PI_READY_DELAY", 0.0)
        if ready_delay:
            time.sleep(ready_delay)
        if self.mode != "no_ready":
            self.send({"type": "agent_ready", "piVersion": VERSION, "capabilities": ["prompt", "steer", "abort"]})
        else:
            self.log("no_ready mode: staying silent")

        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                self.log(f"invalid json on stdin: {line[:120]}")
                continue
            if not isinstance(message, dict):
                continue
            if self._handle(message) == "stop":
                break
        self._stop.set()
        return 0

    def _handle(self, message: dict[str, Any]) -> str | None:
        msg_type = str(message.get("type", ""))
        request_id = message.get("id")
        if msg_type == "prompt":
            return self._on_prompt(message, request_id)
        if msg_type == "steer":
            self._reply(request_id, {"accepted": True})
            self.send(
                {
                    "type": "message_update",
                    "message": {"id": self._current_message_id()},
                    "delta": {"type": "text_delta", "text": "（已收到补充指令）"},
                }
            )
            return None
        if msg_type == "abort":
            self._reply(request_id, {"aborted": True})
            self._stop.set()
            self.send({"type": "agent_settled", "sessionId": self.session_id, "reason": "aborted"})
            return None
        if msg_type == "get_messages":
            self._reply(request_id, {"messages": list(self.messages), "sessionId": self.session_id})
            return None
        if msg_type == "new_session":
            with self._lock:
                self.session_id = uuid.uuid4().hex
                self.messages = []
                self._last_entry_id = None
            self._init_session()
            self.send({"type": "session_created", "sessionId": self.session_id})
            self._reply(request_id, {"sessionId": self.session_id})
            return None
        if msg_type == "switch_session":
            raw_path = str(message.get("sessionPath") or "")
            if not raw_path:
                self._reply_error(request_id, "sessionPath 缺失", code="BAD_REQUEST")
                return None
            session_id = Path(raw_path).stem
            with self._lock:
                self.session_id = session_id
                self.messages = self._load_session(session_id)
                self._last_entry_id = self._last_entry_of(session_id)
            self.send({"type": "session_switched", "sessionId": session_id})
            self._reply(request_id, {"sessionId": session_id, "messages": list(self.messages)})
            return None
        if msg_type == "compact":
            instructions = str(message.get("customInstructions") or "")
            self._reply(
                request_id,
                {"compacted": True, "tokensBefore": 1200, "tokensAfter": 300, "instructions": instructions},
            )
            return None
        # ---- 控制面（与真实 pi rpc-types.ts 对齐）------------------------
        if msg_type == "get_state":
            self._reply_response(request_id, "get_state", self._state())
            return None
        if msg_type == "get_available_models":
            self._reply_response(request_id, "get_available_models", {"models": list(self.models)})
            return None
        if msg_type == "set_model":
            provider = str(message.get("provider") or "")
            model_id = str(message.get("modelId") or "")
            match = next(
                (item for item in self.models if item["id"] == model_id and item["provider"] == provider),
                None,
            )
            if match is None:
                self._reply_error(request_id, f"unknown model: {provider}/{model_id}", code="BAD_REQUEST")
                return None
            with self._lock:
                self.model = dict(match)
            self._reply_response(request_id, "set_model", dict(match))
            return None
        if msg_type == "cycle_model":
            with self._lock:
                index = next((i for i, item in enumerate(self.models) if item["id"] == self.model["id"]), -1)
                self.model = dict(self.models[(index + 1) % len(self.models)])
                current = dict(self.model)
                level = self.thinking_level
            self._reply_response(
                request_id, "cycle_model", {"model": current, "thinkingLevel": level, "isScoped": False}
            )
            return None
        if msg_type == "set_thinking_level":
            level = str(message.get("level") or "")
            if level not in self.thinking_levels:
                self._reply_error(request_id, f"unknown thinking level: {level}", code="BAD_REQUEST")
                return None
            with self._lock:
                self.thinking_level = level
            self._reply_response(request_id, "set_thinking_level", {"level": level})
            return None
        if msg_type == "cycle_thinking_level":
            with self._lock:
                index = self.thinking_levels.index(self.thinking_level)
                self.thinking_level = self.thinking_levels[(index + 1) % len(self.thinking_levels)]
                level = self.thinking_level
            self._reply_response(request_id, "cycle_thinking_level", {"level": level})
            return None
        if msg_type == "set_session_name":
            name = str(message.get("name") or "").strip()
            if not name:
                self._reply_error(request_id, "name 缺失", code="BAD_REQUEST")
                return None
            with self._lock:
                self.session_name = name
            self._append_session({"type": "session_name", "sessionId": self.session_id, "name": name})
            self._reply_response(request_id, "set_session_name", {"name": name})
            return None
        if msg_type == "export_html":
            raw_target = message.get("outputPath")
            target = Path(str(raw_target)) if raw_target else self.session_dir / f"{self.session_id}.html"
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    f"<!doctype html><html><body><h1>{self.session_id}</h1></body></html>",
                    encoding="utf-8",
                )
            except OSError as exc:
                self._reply_error(request_id, f"export failed: {exc}", code="INTERNAL_ERROR")
                return None
            self._reply_response(request_id, "export_html", {"path": str(target)})
            return None
        if msg_type == "get_session_stats":
            with self._lock:
                count = len(self.messages)
            self._reply_response(
                request_id,
                "get_session_stats",
                {
                    "sessionId": self.session_id,
                    "messageCount": count,
                    "turns": max(0, count // 2),
                    "tokensIn": 1200,
                    "tokensOut": 300,
                },
            )
            return None
        if msg_type == "get_fork_messages":
            self._reply_response(request_id, "get_fork_messages", {"messages": self._fork_messages()})
            return None
        if msg_type in {"fork", "clone"}:
            entry_id = str(message.get("entryId") or "")
            records = self._session_records(self.session_id)
            if msg_type == "fork":
                if not entry_id:
                    self._reply_error(request_id, "entryId 缺失", code="BAD_REQUEST")
                    return None
                selected = self._chain_upto(records, entry_id)
                if selected is None:
                    self._reply_error(request_id, "entry 不存在", code="BAD_REQUEST")
                    return None
            else:
                selected = [item for item in records if item.get("type") != "session"]
                if not selected:
                    self._reply_error(request_id, "Cannot clone session: no current entry selected", code="BAD_REQUEST")
                    return None
            new_id = uuid.uuid4().hex
            with self._lock:
                previous_leaf = self._last_entry_id
                self._last_entry_id = None
                header = {"type": "session", "sessionId": new_id, "cwd": os.getcwd(), "createdAt": time.time()}
                self._write_records(self.session_dir / f"{new_id}.jsonl", [header] + selected)
                self.session_id = new_id
                self.messages = [item for item in selected if item.get("type") == "message"]
                text = ""
                if msg_type == "fork":
                    text = _message_text(next((i for i in selected if i.get("id") == entry_id), {}))
                self.log(f"{msg_type}: {previous_leaf} -> {self._last_entry_id}")
            self.send({"type": "session_created", "sessionId": self.session_id})
            self._reply_response(
                request_id,
                msg_type,
                {"cancelled": False, "text": text} if msg_type == "fork" else {"cancelled": False},
            )
            return None
        if msg_type == "extension_ui_response":
            permission_id = str(message.get("permissionId") or message.get("id") or "")
            return self._on_ui_response(permission_id, message)
        if msg_type in {"shutdown", "exit"}:
            self._reply(request_id, {"ok": True})
            return "stop"
        self._reply_error(request_id, f"unknown command: {msg_type}", code="RPC_PARSE_ERROR")
        return None

    # ---- 会话读取 -------------------------------------------------------
    def _session_records(self, session_id: str) -> list[dict[str, Any]]:
        """整份会话文件的原始行（含头行与所有条目）。"""
        path = self.session_dir / f"{session_id}.jsonl"
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
        except OSError:
            return []
        return records

    def _last_entry_of(self, session_id: str) -> str | None:
        for record in reversed(self._session_records(session_id)):
            if record.get("type") != "session" and record.get("id"):
                return str(record["id"])
        return None

    def _chain_upto(self, records: list[dict[str, Any]], entry_id: str) -> list[dict[str, Any]] | None:
        """从根到 ``entry_id`` 的祖先链（含自身），按文件顺序返回。"""
        entries = [item for item in records if item.get("type") != "session"]
        by_id = {str(item.get("id")): item for item in entries}
        if entry_id not in by_id:
            return None
        chain_ids: list[str] = []
        cursor: str | None = entry_id
        seen: set[str] = set()
        while cursor and cursor in by_id and cursor not in seen:
            seen.add(cursor)
            chain_ids.append(cursor)
            parent = by_id[cursor].get("parentId")
            cursor = str(parent) if parent else None
        wanted = set(chain_ids)
        return [item for item in entries if str(item.get("id")) in wanted]

    def _fork_messages(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for record in self._session_records(self.session_id):
            if record.get("type") != "message":
                continue
            if str(record.get("role") or "") != "user":
                continue
            items.append({"entryId": str(record.get("id") or ""), "text": _message_text(record)})
        return items

    def _load_session(self, session_id: str) -> list[dict[str, Any]]:
        path = self.session_dir / f"{session_id}.jsonl"
        if not path.exists():
            return []
        messages: list[dict[str, Any]] = []
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict) and record.get("type") == "message":
                    messages.append(record)
        except OSError:
            return []
        return messages

    # ---- 响应 -----------------------------------------------------------
    def _reply(self, request_id: Any, result: dict[str, Any]) -> None:
        self.send({"type": "result", "id": request_id, "ok": True, "result": result})

    def _reply_response(self, request_id: Any, command: str, data: dict[str, Any]) -> None:
        """pi 真实回包形状：``{"type":"response","command":..,"success":true,"data":{..}}``。"""
        self.send({"type": "response", "id": request_id, "command": command, "success": True, "data": data})

    def _state(self) -> dict[str, Any]:
        with self._lock:
            session_id = self.session_id
            name = self.session_name
            model = dict(self.model)
            level = self.thinking_level
            count = len(self.messages)
            busy = self._busy
        state: dict[str, Any] = {
            "model": model,
            "thinkingLevel": level,
            "isStreaming": busy,
            "isCompacting": False,
            "steeringMode": "all",
            "followUpMode": "all",
            "sessionFile": str(self.session_dir / f"{session_id}.jsonl"),
            "sessionId": session_id,
            "autoCompactionEnabled": True,
            "messageCount": count,
            "pendingMessageCount": 0,
        }
        if name:
            state["sessionName"] = name
        return state

    def _reply_error(self, request_id: Any, message: str, *, code: str = "INTERNAL_ERROR") -> None:
        self.send({"type": "error", "id": request_id, "error": {"code": code, "message": message}})

    # ---- turn -----------------------------------------------------------
    def _current_message_id(self) -> str:
        return f"msg-{uuid.uuid4().hex[:12]}"

    def _on_prompt(self, message: dict[str, Any], request_id: Any) -> str | None:
        with self._lock:
            if self._busy:
                self._reply_error(request_id, "agent busy", code="AGENT_BUSY")
                return None
            self._busy = True
        # 与 pi 0.74 的 RPC 协议对齐：prompt 的正文放在 ``message`` 字段；
        # 保留对 ``text`` 的兼容，避免旧夹具/旧脚本直接失效。
        text = str(message.get("message") or message.get("text") or "")
        if not self._session_path().exists():
            self._init_session(title=text.strip().splitlines()[0][:60] if text.strip() else None)
        self.messages.append({"type": "message", "role": "user", "content": text, "createdAt": time.time()})
        self._append_session({"type": "message", "role": "user", "content": text, "createdAt": time.time()})
        self._reply(request_id, {"turnId": f"turn-{uuid.uuid4().hex[:8]}", "sessionId": self.session_id})
        self.turn_thread = threading.Thread(target=self._run_turn, args=(text,), name="fake-turn", daemon=True)
        self.turn_thread.start()
        return None

    def _run_turn(self, prompt_text: str) -> None:
        message_id = self._current_message_id()
        tool_call_id = f"call-{uuid.uuid4().hex[:8]}"
        try:
            if self.mode == "hang_turn":
                self.log("hang_turn: never settling")
                self._stop.wait(3600)
                return
            self.send({"type": "agent_start", "sessionId": self.session_id, "messageId": message_id})

            chunks = [DELTA_TEMPLATE[index % len(DELTA_TEMPLATE)] for index in range(self.delta_count)]
            for chunk in chunks:
                if self._stop.is_set():
                    return
                self.send(
                    {
                        "type": "message_update",
                        "message": {"id": message_id},
                        "delta": {"type": "text_delta", "text": chunk},
                    }
                )
                if self.delta_delay:
                    time.sleep(self.delta_delay)

            if self.mode == "flood":
                for index in range(400):
                    self.send(
                        {
                            "type": "message_update",
                            "message": {"id": message_id},
                            "delta": {"type": "text_delta", "text": f"块{index}"},
                        }
                    )
                self.send({"type": "message_update", "message": {"id": message_id}, "delta": {"type": "thinking_delta", "text": "思考片段"}})

            if not self.no_ui:
                self.send(
                    {
                        "type": "tool_execution_start",
                        "toolCallId": tool_call_id,
                        "name": "bash",
                        "args": {"command": self.tool_command},
                    }
                )
                answer = self._ask_permission(message_id, prompt_text)
                self.send(
                    {
                        "type": "tool_execution_end",
                        "toolCallId": tool_call_id,
                        "name": "bash",
                        "result": {"ok": True, "answer": answer},
                    }
                )

            final_text = "".join(chunks)
            self.messages.append({"type": "message", "role": "assistant", "content": final_text, "createdAt": time.time()})
            self._append_session(
                {"type": "message", "role": "assistant", "content": final_text, "createdAt": time.time()}
            )
            if self.mode == "exit_mid_turn":
                self.log("exit_mid_turn: crashing before settle")
                os._exit(9)
            self.send({"type": "agent_settled", "sessionId": self.session_id, "reason": "completed"})
        finally:
            with self._lock:
                self._busy = False

    # ---- 权限对话框 -----------------------------------------------------
    def _pick_ui_method(self, prompt_text: str) -> str:
        if self.forced_ui:
            return self.forced_ui
        lowered = prompt_text.lower()
        for kind in ("editor", "input", "confirm"):
            if kind in lowered:
                return kind
        return "select"

    def _ask_permission(self, message_id: str, prompt_text: str) -> dict[str, Any] | None:
        permission_id = f"perm-{uuid.uuid4().hex[:8]}"
        method = self._pick_ui_method(prompt_text)
        event: dict[str, Any] = {
            "type": "extension_ui_request",
            "method": method,
            "permissionId": permission_id,
            "messageId": message_id,
            "title": "是否允许执行这条命令？" if method in {"select", "confirm"} else "请补充信息",
        }
        if method == "select":
            event["options"] = DEFAULT_OPTIONS
            event["defaultIndex"] = 2  # 最保守的一项默认选中
        elif method == "confirm":
            event["default"] = False
        elif method == "input":
            event["placeholder"] = "请输入分支名"
            event["secret"] = False
        else:
            event["initialText"] = "# 在这里编辑提交说明\n"
            event["language"] = "markdown"

        waiter = threading.Event()
        with self._lock:
            self._waiters[permission_id] = waiter
        self.send(event)
        answered = waiter.wait(self.ui_timeout)
        with self._lock:
            self._waiters.pop(permission_id, None)
            answer = self._answers.pop(permission_id, None)
        if not answered:
            self.log(f"permission {permission_id} timed out")
            return None
        return answer

    def _on_ui_response(self, permission_id: str, message: dict[str, Any]) -> str | None:
        answer = message.get("answer")
        with self._lock:
            self._answers[permission_id] = answer if isinstance(answer, dict) else {"value": answer}
            waiter = self._waiters.get(permission_id)
        if waiter is not None:
            waiter.set()
        self._reply(message.get("id"), {"accepted": True})
        return None


def main(argv: list[str]) -> int:
    if "--version" in argv or "-v" in argv:
        print(VERSION)
        return 0
    if "--mode" in argv:
        index = argv.index("--mode")
        mode = argv[index + 1] if index + 1 < len(argv) else ""
        if mode and mode != "rpc":
            sys.stderr.write(f"[fake_pi] unsupported mode: {mode}\n")
            return 2
    session_dir = os.environ.get("FAKE_PI_SESSION_DIR")
    resolved_dir = Path(session_dir).expanduser() if session_dir else Path.cwd() / ".fake-pi-sessions"
    return FakePi(session_dir=resolved_dir).run()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
