"""会话 .jsonl 扫描与 _trash 删除（PRD §7.2 / §7.6）。

真实 pi（0.7x）把会话写在 ``~/.pi/agent/sessions/<cwd-slug>/*.jsonl``；旧版布局是
``~/.pi/agent/sessions/*.jsonl``。两种都要支持，因此列表与按 id 定位都递归扫描，
并跳过任意层的 ``_trash``。删除 = 移动到根目录 ``_trash``，**不做物理删除**；
当前打开的会话拒绝此操作。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .errors import ErrorCode, PimacError
from .security import ensure_within

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
DEFAULT_ROOT = Path.home() / ".pi" / "agent" / "sessions"
TRASH_DIRNAME = "_trash"

# _trash 回收站阈值（评审 P3）：删除只做"移入 _trash"，此前既没有容量可见性，
# 也没有任何回收手段，长期使用后 _trash 只增不减。这里给三个默认上限，接口对
# 外暴露"当前占用 / 是否超限"，并提供显式 GC（默认 dry-run）。
TRASH_MAX_BYTES = 512 * 1024 * 1024  # 512 MiB
TRASH_MAX_ENTRIES = 500
TRASH_MAX_AGE_DAYS = 30


@dataclass(slots=True)
class SessionSummary:
    session_id: str
    path: str
    title: str
    created_at: float | None
    updated_at: float
    size: int
    message_count: int
    cwd: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessionId": self.session_id,
            "path": self.path,
            "title": self.title,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "size": self.size,
            "messageCount": self.message_count,
            "cwd": self.cwd,
        }


def _read_head(path: Path, max_lines: int = 20) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(max_lines):
                line = handle.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    items.append(payload)
    except OSError:
        return []
    return items


def _read_tail(path: Path, max_lines: int = 200, *, max_bytes: int = 256 * 1024) -> list[dict[str, Any]]:
    """从文件尾部向前读，用于取「追加式」元数据。

    pi 的 ``set_session_name`` 不是改文件头，而是往 .jsonl **末尾追加**一条
    ``{"type":"session_info","name":...}``（见 pi ``session-manager.js`` 的
    ``appendSessionInfo`` / ``getSessionName``：后者反向遍历取**最后一条**）。
    只读头部 ``_read_head`` 会读不到任何真实会话（长度几乎必超 20 行）的重命名，
    列表标题就永远停在 sessionId 上。

    ``max_bytes`` 限制单次读取量：改名事件通常在结尾附近，256 KiB 窗口足够；
    文件更大时退化为「窗口内查找」，与 pi 的「全文件反向查找」语义接近且不放大 IO。
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            start = max(0, size - max_bytes)
            handle.seek(start)
            chunk = handle.read()
    except OSError:
        return []
    lines = chunk.splitlines()
    if start > 0 and lines:
        # 首行很可能是被窗口切断的半条记录，丢弃避免误解析。
        lines = lines[1:]
    items: list[dict[str, Any]] = []
    for raw in lines[-max_lines:]:
        try:
            line = raw.decode("utf-8", errors="replace").strip()
        except Exception:  # pragma: no cover - decode 已兜底，此处仅防御
            continue
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            items.append(payload)
    return items


def _apply_session_name(meta: dict[str, Any], tail: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """用尾部最新的 ``session_info`` 覆盖标题；空名称表示用户清空了标题。"""
    latest: str | None = None
    for item in tail:
        if item.get("type") != "session_info":
            continue
        if "name" not in item:
            continue
        raw = item.get("name")
        latest = "" if raw is None else str(raw).strip()
    if latest is not None:
        meta["title"] = latest
    return meta


def _iter_session_files(root: Path) -> Iterable[Path]:
    """递归遍历会话文件，跳过任意层的 ``_trash``，且不跟随目录符号链接。"""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if name != TRASH_DIRNAME]
        for name in filenames:
            if name.endswith(".jsonl"):
                yield Path(dirpath) / name


def iter_session_files(root: Path) -> Iterable[Path]:
    """公开入口：跨模块（用量聚合）复用同一套遍历口径（跳过 _trash / 不跟符号链接）。"""
    return _iter_session_files(root)


def _count_lines(path: Path) -> int:
    count = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.strip():
                    count += 1
    except OSError:
        return 0
    return count


def _extract_meta(head: Iterable[dict[str, Any]]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for item in head:
        for key in ("sessionId", "session_id", "id"):
            if key in item and "sessionId" not in meta and item.get(key):
                meta["sessionId"] = str(item[key])
        for key in ("title", "name", "summary"):
            if key in item and "title" not in meta and item.get(key):
                meta["title"] = str(item[key])
        for key in ("cwd", "projectPath", "workdir"):
            if key in item and "cwd" not in meta and item.get(key):
                meta["cwd"] = str(item[key])
        for key in ("createdAt", "created_at", "timestamp"):
            if key in item and "createdAt" not in meta and isinstance(item.get(key), (int, float)):
                meta["createdAt"] = float(item[key])
    return meta


class SessionStore:
    def __init__(
        self,
        root: Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
        open_session_getter: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.root = Path(root or DEFAULT_ROOT).expanduser()
        self._clock = clock
        self._open_getter = open_session_getter or (lambda: ())

    # ---- 工具 -----------------------------------------------------------
    def ensure_root(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def _validate_id(self, session_id: str) -> str:
        if not session_id or not SESSION_ID_RE.match(session_id):
            raise PimacError(ErrorCode.PATH_ESCAPE, "非法的会话 ID。")
        return session_id

    def session_path(self, session_id: str) -> Path:
        """按 id 定位会话文件：先看根目录扁平布局，再递归找 ``<project-slug>/``。

        真实 pi 1.x 的会话文件名是 ``<timestamp>_<sessionId>.jsonl``，而 header 里的
        ``id`` 才是 pi 的 ``sessionId``（例如 ``get_state.sessionId``）。因此匹配顺序：
        1. 根目录扁平 ``<id>.jsonl``（旧布局 / fake_pi / 测试夹具）；
        2. 递归文件名 stem 等于 id 或以 ``_<id>`` 结尾（真实 pi 命名）；
        3. 兜底读 header 的 ``sessionId`` 字段（改名或手工复制的文件）。
        """
        self._validate_id(session_id)
        root = self.root.resolve()
        flat = (self.root / f"{session_id}.jsonl").resolve()
        ensure_within(root, flat)
        if flat.is_file():
            return flat

        def _pick(predicate) -> Path | None:
            best: Path | None = None
            best_mtime = -1.0
            for candidate in _iter_session_files(self.root):
                try:
                    resolved = ensure_within(root, candidate.resolve())
                except PimacError:
                    continue
                if not resolved.is_file() or not predicate(resolved):
                    continue
                mtime = resolved.stat().st_mtime
                if best is None or mtime > best_mtime:
                    best = resolved
                    best_mtime = mtime
            return best

        best = _pick(lambda path: path.stem == session_id or path.stem.endswith(f"_{session_id}"))
        if best is None:
            best = _pick(lambda path: _extract_meta(_read_head(path)).get("sessionId") == session_id)
        # 找不到时返回根目录候选路径，保持既有调用方 ``not path.exists()`` 的语义。
        return best if best is not None else flat

    def is_open(self, session_id: str) -> bool:
        return session_id in set(self._open_getter())

    # ---- 列表 -----------------------------------------------------------
    def list_sessions(self, keyword: str | None = None, limit: int = 200) -> list[SessionSummary]:
        if not self.root.exists():
            return []
        keyword_lower = (keyword or "").strip().lower()
        root = self.root.resolve()
        # 同一 id 可能同时出现在扁平根目录与项目子目录（例如手工复制做恢复），
        # 以 mtime 最新的一份为准，避免列表出现重复项。
        found: dict[str, SessionSummary] = {}
        for path in _iter_session_files(self.root):
            if not path.is_file():
                continue
            try:
                resolved = ensure_within(root, path.resolve())
            except PimacError:
                continue
            head = _read_head(resolved)
            meta = _apply_session_name(_extract_meta(head), _read_tail(resolved))
            # canonical sessionId 优先取 header：真实 pi 文件名带时间戳前缀，但 pi 的
            # ``get_state.sessionId`` / ``session_switched`` 事件给的都是 header 里的 id。
            session_id = str(meta.get("sessionId") or path.stem)
            title = meta.get("title") or session_id
            if keyword_lower and keyword_lower not in title.lower() and keyword_lower not in session_id.lower():
                continue
            stat = resolved.stat()
            summary = SessionSummary(
                session_id=session_id,
                path=str(resolved),
                title=title,
                created_at=meta.get("createdAt") or stat.st_ctime,
                updated_at=stat.st_mtime,
                size=stat.st_size,
                message_count=_count_lines(resolved),
                cwd=meta.get("cwd"),
            )
            existing = found.get(session_id)
            if existing is None or summary.updated_at > existing.updated_at:
                found[session_id] = summary
        summaries = sorted(found.values(), key=lambda item: item.updated_at, reverse=True)
        return summaries[:limit]

    def get(self, session_id: str) -> SessionSummary | None:
        path = self.session_path(session_id)
        if not path.exists():
            return None
        head = _read_head(path)
        meta = _apply_session_name(_extract_meta(head), _read_tail(path))
        stat = path.stat()
        return SessionSummary(
            session_id=session_id,
            path=str(path),
            title=meta.get("title") or session_id,
            created_at=meta.get("createdAt") or stat.st_ctime,
            updated_at=stat.st_mtime,
            size=stat.st_size,
            message_count=_count_lines(path),
            cwd=meta.get("cwd"),
        )

    # ---- 重命名（写回文件） ---------------------------------------------
    def append_session_name(self, session_id: str, name: str) -> dict[str, Any]:
        """把标题以 pi 官方 ``session_info`` 记录追加到会话文件末尾。

        为什么需要兜底写回：pi 的 RPC ``set_session_name`` 只改内存态。当 pi 进程内的
        会话还没 flush（``_persist`` 要求 fileEntries 中已存在 assistant 消息，否则仅置
        ``flushed = False`` 不写盘）时，这条记录根本不会落盘——于是出现
        「rename 返回 success，磁盘毫无变化」，列表怎么刷新都看不到新名字。

        这里在 RPC 成功后再补一次 append，字段结构与 pi ``appendSessionInfo`` 一致，
        pi 读回时按「最后一条 session_info 胜出」处理，两端显示一致。
        名称未变化时直接跳过，避免每次重命名都堆一行。
        """
        name = name.strip()
        if not name:
            raise PimacError(ErrorCode.BAD_REQUEST, "会话名称不能为空。")
        path = self.session_path(session_id)
        if not path.exists():
            raise PimacError(ErrorCode.SESSION_NOT_FOUND, "会话文件不存在。")
        latest = None
        for item in _read_tail(path):
            if item.get("type") == "session_info" and "name" in item:
                latest = str(item.get("name") or "").strip()
        if latest == name:
            return {"sessionId": session_id, "path": str(path), "name": name, "written": False}
        entry = {
            "type": "session_info",
            "id": f"pimac-{uuid.uuid4().hex[:8]}",
            "parentId": None,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "name": name,
        }
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            raise PimacError(
                ErrorCode.SESSION_FILE_LOCKED,
                "会话文件写入失败，重命名可能未生效。",
                details={"path": str(path), "reason": str(exc)},
            ) from exc
        return {"sessionId": session_id, "path": str(path), "name": name, "written": True}

    # ---- 删除（移动到 _trash）------------------------------------------
    def delete(self, session_id: str, *, allow_open: bool = False) -> dict[str, Any]:
        if self.is_open(session_id) and not allow_open:
            raise PimacError(ErrorCode.SESSION_FILE_LOCKED, "当前打开的会话不能删除，请先切换到其他会话。")
        path = self.session_path(session_id)
        if not path.exists():
            raise PimacError(ErrorCode.SESSION_NOT_FOUND, "会话文件不存在。")
        trash = self.root / TRASH_DIRNAME
        trash.mkdir(parents=True, exist_ok=True)
        target = trash / f"{session_id}.{int(self._clock())}.jsonl"
        shutil.move(str(path), str(target))
        return {
            "sessionId": session_id,
            "trashed": True,
            "trashPath": str(target.resolve()),
            "originalPath": str(path),
        }

    def trash_entries(self) -> list[dict[str, Any]]:
        trash = self.root / TRASH_DIRNAME
        if not trash.exists():
            return []
        entries: list[dict[str, Any]] = []
        for path in sorted(trash.glob("*.jsonl")):
            stat = path.stat()
            entries.append({"path": str(path), "size": stat.st_size, "updatedAt": stat.st_mtime})
        return entries

    def trash_stats(self) -> dict[str, Any]:
        """_trash 当前占用与阈值，供 UI 提示"回收站该清了"（评审 P3）。"""
        entries = self.trash_entries()
        total = sum(int(entry["size"]) for entry in entries)
        oldest = min((entry["updatedAt"] for entry in entries), default=None)
        newest = max((entry["updatedAt"] for entry in entries), default=None)
        return {
            "count": len(entries),
            "bytes": total,
            "oldestAt": oldest,
            "newestAt": newest,
            "overLimit": total > TRASH_MAX_BYTES or len(entries) > TRASH_MAX_ENTRIES,
            "limits": {
                "maxBytes": TRASH_MAX_BYTES,
                "maxEntries": TRASH_MAX_ENTRIES,
                "maxAgeDays": TRASH_MAX_AGE_DAYS,
            },
        }

    def collect_trash(
        self,
        *,
        dry_run: bool = True,
        max_age_days: int = TRASH_MAX_AGE_DAYS,
        max_entries: int = TRASH_MAX_ENTRIES,
        max_bytes: int = TRASH_MAX_BYTES,
    ) -> dict[str, Any]:
        """_trash 简易 GC（评审 P3）。

        规则（按最旧优先）：
        1. 超过 ``max_age_days`` 的条目删除；
        2. 剩余条目若仍超过 ``max_entries`` 或 ``max_bytes``，继续从最旧的删到不超限。

        **默认 ``dry_run=True``**：只回报"将会删掉什么"，不做任何物理删除；调用方必须
        显式传 ``dry_run=False`` 才会真删。删除对象仅限 ``_trash`` 目录内的一层
        ``*.jsonl``，且逐个过 ``ensure_within``，不会碰到活动会话文件。
        活动会话不在 ``_trash`` 里（``list_sessions`` 用非递归 glob），因此 GC 不会
        影响任何可见会话。
        """
        trash = self.root / TRASH_DIRNAME
        entries = self.trash_entries()
        now = self._clock()
        age_cutoff = now - max(float(max_age_days), 0.0) * 86400.0

        # 最旧在前，保证"先删最老的"
        ordered = sorted(entries, key=lambda entry: (entry["updatedAt"], entry["path"]))
        victims: list[dict[str, Any]] = []
        survivors: list[dict[str, Any]] = []
        for entry in ordered:
            if entry["updatedAt"] <= age_cutoff:
                victims.append(entry)
            else:
                survivors.append(entry)

        kept_bytes = sum(int(entry["size"]) for entry in survivors)
        while survivors and (len(survivors) > max_entries or kept_bytes > max_bytes):
            dropped = survivors.pop(0)
            victims.append(dropped)
            kept_bytes -= int(dropped["size"])

        removed: list[dict[str, Any]] = []
        if not dry_run and trash.exists():
            for entry in victims:
                path = ensure_within(trash, Path(entry["path"]))
                if path.parent != Path(os.path.realpath(trash)):
                    # 只处理 _trash 一层下的文件
                    continue
                if path.suffix != ".jsonl":
                    continue
                try:
                    path.unlink()
                except FileNotFoundError:
                    # 与并发删除撞上，忽略
                    continue
                removed.append(entry)

        removed_for_report = victims if dry_run else removed
        return {
            "dryRun": dry_run,
            "scannedCount": len(entries),
            "scannedBytes": sum(int(entry["size"]) for entry in entries),
            "removed": removed_for_report,
            "removedCount": len(removed_for_report),
            "freedBytes": sum(int(entry["size"]) for entry in removed_for_report),
            "keptCount": len(survivors),
            "keptBytes": kept_bytes,
            "limits": {"maxBytes": max_bytes, "maxEntries": max_entries, "maxAgeDays": max_age_days},
            "stats": self.trash_stats(),
        }

    # ---- 转录读取 -------------------------------------------------------
    def read_transcript(self, session_id: str, limit: int = 500) -> dict[str, Any]:
        path = self.session_path(session_id)
        if not path.exists():
            raise PimacError(ErrorCode.SESSION_NOT_FOUND, "会话文件不存在。")
        messages: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    messages.append(json.loads(line))
                except json.JSONDecodeError:
                    messages.append({"type": "unparsed", "raw": line[:400]})
        return {
            "sessionId": session_id,
            "path": str(path),
            "count": len(messages),
            "messages": messages[-limit:],
        }

    # ---- 条目树（/tree）-------------------------------------------------
    def read_tree(self, session_id: str) -> dict[str, Any]:
        """把会话 ``.jsonl`` 还原成条目树：每行是 ``{id, parentId, type, ...}``。

        pi 不通过 RPC 暴露树结构（``get_messages`` 只回扁平消息），因此这里直接读盘。
        只读、不改文件；父节点缺失的条目按根节点处理（旧文件或损坏行不会让整棵树报错）。
        """
        path = self.session_path(session_id)
        if not path.exists():
            raise PimacError(ErrorCode.SESSION_NOT_FOUND, "会话文件不存在。")
        nodes: list[dict[str, Any]] = []
        meta: dict[str, Any] = {}
        leaf_id: str | None = None
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                entry_id = payload.get("id")
                if not entry_id:
                    # 头行（type=session）没有 id，只贡献元信息。
                    for key in ("title", "name", "cwd", "createdAt", "sessionId"):
                        if key in payload and key not in meta and payload.get(key):
                            meta[key] = payload[key]
                    continue
                entry_id = str(entry_id)
                nodes.append(
                    {
                        "entryId": entry_id,
                        "parentId": (str(payload["parentId"]) if payload.get("parentId") else None),
                        "type": str(payload.get("type") or "unknown"),
                        "timestamp": payload.get("timestamp"),
                        "role": _entry_role(payload),
                        "preview": _entry_preview(payload),
                        "isLeaf": False,
                    }
                )
                leaf_id = entry_id
        for node in nodes:
            if node["entryId"] == leaf_id:
                node["isLeaf"] = True
        return {
            "sessionId": session_id,
            "path": str(path),
            "title": str(meta.get("title") or meta.get("name") or ""),
            "cwd": str(meta.get("cwd") or "") or None,
            "leafId": leaf_id,
            "count": len(nodes),
            "nodes": nodes,
        }


def _entry_role(payload: dict[str, Any]) -> str | None:
    """条目所属角色：``message`` 取 message.role，其余条目按 type 归类。

    真实 pi 把消息体嵌在 ``message`` 里（``{"type":"message","message":{"role":...}}``），
    但历史文件和替身也可能把 ``role`` 平铺在顶层，两种都要认。
    """
    message = payload.get("message")
    for source in (message, payload):
        if isinstance(source, dict):
            role = source.get("role")
            if isinstance(role, str) and role:
                return role
    entry_type = str(payload.get("type") or "")
    return entry_type or None


def _entry_preview(payload: dict[str, Any], limit: int = 160) -> str:
    """给树视图用的一行摘要：消息取文本，非消息条目取关键字段。"""
    entry_type = str(payload.get("type") or "")
    if entry_type != "message":
        parts: list[str] = []
        for key in ("provider", "modelId", "thinkingLevel", "name", "summary"):
            value = payload.get(key)
            if value:
                parts.append(str(value))
        return " · ".join(parts)[:limit]
    message = payload.get("message")
    if not isinstance(message, dict):
        # 平铺格式：role/content 直接挂在条目上
        message = payload
    content = message.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                chunks.append(str(part.get("text") or ""))
        text = " ".join(chunks)
    return " ".join(text.split())[:limit]
