"""会话用量聚合：今日 / 最近 N 天 token、缓存命中率、成本与按日 / 按模型拆分。

数据源是 pi 落盘的会话文件（``~/.pi/agent/sessions/**/*.jsonl``）里 assistant 消息的
``message.usage``（形状钉在 ``tests/test_usage.py`` 的 ``PI_MESSAGE_END``）。pi 每次
写消息都会把 usage 写进文件，所以**会话文件本身就是账本**：这里只读文件、不碰 pi 进程，
也不需要另建数据库或后台任务，重启后统计不丢。

口径（与 ``web/src/lib/usage.ts`` 的展示口径一致）：

- 归属日：条目顶层 ``timestamp``（ISO8601）按**本地时区**落到日期；缺失时退回
  ``message.timestamp``（毫秒时间戳）；两者都没有的条目计入 ``skipped``，不猜。
- 缓存命中率：``cacheRead / (input + cacheRead)``，分母为 0 时给 ``None``。
  即「输入里有多少比例是命中缓存的」——input 是未命中部分，和 pi / OpenAI 的
  cached_tokens 口径一致。
- 成本：``usage.cost`` 可能是数字也可能是 ``{total: n}``，按总成本累加
  （单位由 provider 决定，通常 USD）。
- 跳过任意层 ``_trash``、不跟随目录符号链接（复用 ``sessions.iter_session_files``）。
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Iterator

from .sessions import iter_session_files

DEFAULT_DAYS = 30
MAX_DAYS = 365


@dataclass(slots=True)
class UsageRecord:
    ts: datetime  # UTC aware
    model: str
    provider: str
    input: int
    output: int
    cache_read: int
    cache_write: int
    total_tokens: int
    cost: float


@dataclass(slots=True)
class UsageScan:
    records: list[UsageRecord]
    files: int
    skipped: int


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return 0
    return 0


def _cost(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return _cost(value.get("total"))
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def _parse_iso(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp = float(value)
        if stamp > 1e11:  # 毫秒
            stamp /= 1000.0
        try:
            return datetime.fromtimestamp(stamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _entry_record(entry: dict[str, Any]) -> tuple[UsageRecord | None, bool]:
    """解析一条 JSONL 条目，返回 ``(record, skipped)``。非 assistant usage 条目返回 (None, False)。"""
    message = entry.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None, False
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None, False
    ts = _parse_iso(entry.get("timestamp")) or _parse_iso(message.get("timestamp"))
    if ts is None:
        return None, True
    model = message.get("model")
    provider = message.get("provider")
    return (
        UsageRecord(
            ts=ts,
            model=str(model) if model else "unknown",
            provider=str(provider) if provider else "unknown",
            input=_int(usage.get("input")),
            output=_int(usage.get("output")),
            cache_read=_int(usage.get("cacheRead")),
            cache_write=_int(usage.get("cacheWrite")),
            total_tokens=_int(usage.get("totalTokens")),
            cost=_cost(usage.get("cost")),
        ),
        False,
    )


def scan_usage(root: Path) -> UsageScan:
    """扫描 root 下所有会话文件里的 assistant usage 条目（只读、容错坏行）。"""
    records: list[UsageRecord] = []
    files = 0
    skipped = 0
    for path in iter_session_files(Path(root)):
        files += 1
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                record, was_skipped = _entry_record(entry)
                if record is not None:
                    records.append(record)
                elif was_skipped:
                    skipped += 1
    return UsageScan(records=records, files=files, skipped=skipped)


class _Bucket:
    __slots__ = ("input", "output", "cache_read", "cache_write", "total_tokens", "cost", "messages")

    def __init__(self) -> None:
        self.input = 0
        self.output = 0
        self.cache_read = 0
        self.cache_write = 0
        self.total_tokens = 0
        self.cost = 0.0
        self.messages = 0

    def add(self, record: UsageRecord) -> None:
        self.input += record.input
        self.output += record.output
        self.cache_read += record.cache_read
        self.cache_write += record.cache_write
        self.total_tokens += record.total_tokens
        self.cost += record.cost
        self.messages += 1

    def to_dict(self, **extra: Any) -> dict[str, Any]:
        denominator = self.input + self.cache_read
        payload: dict[str, Any] = {
            **extra,
            "input": self.input,
            "output": self.output,
            "cacheRead": self.cache_read,
            "cacheWrite": self.cache_write,
            "totalTokens": self.total_tokens,
            "cost": round(self.cost, 6),
            "messages": self.messages,
            "cacheHitRate": round(self.cache_read / denominator, 4) if denominator > 0 else None,
        }
        return payload


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def summarize_usage(
    root: Path,
    *,
    days: int = DEFAULT_DAYS,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    """聚合最近 ``days`` 天（含今天）的用量；返回可直接 JSON 化的字典。"""
    days = max(1, min(int(days), MAX_DAYS))
    zone = tz or _local_tz()
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=zone)
    current = current.astimezone(zone)
    today = current.date()
    start = today - timedelta(days=days - 1)

    scan = scan_usage(root)
    total = _Bucket()
    today_bucket = _Bucket()
    per_day: dict[date, _Bucket] = {start + timedelta(days=offset): _Bucket() for offset in range(days)}
    per_model: dict[tuple[str, str], _Bucket] = {}

    for record in scan.records:
        day = record.ts.astimezone(zone).date()
        if day < start or day > today:
            continue
        total.add(record)
        per_day[day].add(record)
        if day == today:
            today_bucket.add(record)
        per_model.setdefault((record.provider, record.model), _Bucket()).add(record)

    models = [
        bucket.to_dict(provider=provider, model=model)
        for (provider, model), bucket in per_model.items()
    ]
    models.sort(key=lambda item: (item["totalTokens"], item["input"] + item["output"]), reverse=True)

    return {
        "generatedAt": current.isoformat(timespec="seconds"),
        "timezone": getattr(zone, "key", None) or str(zone),
        "days": days,
        "startDate": start.isoformat(),
        "endDate": today.isoformat(),
        "today": today_bucket.to_dict(date=today.isoformat()),
        "range": total.to_dict(),
        "byDay": [per_day[day].to_dict(date=day.isoformat()) for day in sorted(per_day)],
        "byModel": models,
        "scan": {"files": scan.files, "skipped": scan.skipped},
    }


CSV_COLUMNS = (
    "date",
    "input",
    "output",
    "cacheRead",
    "cacheWrite",
    "totalTokens",
    "cost",
    "messages",
    "cacheHitRate",
)


def usage_csv(summary: dict[str, Any]) -> str:
    """把按日明细导出成 CSV（一行一天，空天也保留，便于表格画图）。"""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in summary.get("byDay", []):
        clean = {key: row.get(key) for key in CSV_COLUMNS}
        if clean["cacheHitRate"] is None:
            clean["cacheHitRate"] = ""
        writer.writerow(clean)
    return buffer.getvalue()
