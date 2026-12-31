"""用量聚合与导出口径（``picore/picore/usage.py`` + ``/api/usage/*``）。

钉住四件对外可观察的事：
1. 归属日按本地时区切（UTC 跨日时不能算到昨天）；
2. 缓存命中率 = cacheRead / (input + cacheRead)，分母 0 时给 null；
3. 窗口外记录不进合计，``_trash`` 与坏行不影响结果；
4. 导出的 CSV 是「一行一天」的表，JSON 与 summary 同构，未知 format 被拒。
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from picore import usage as usage_mod

UTC8 = timezone(timedelta(hours=8))


def _assistant(
    ts: str,
    *,
    model: str = "qwen3.8-flash",
    provider: str = "bailian",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_read: int = 300,
    cache_write: int = 0,
    total: int = 450,
    cost: object = None,
) -> dict:
    return {
        "type": "message",
        "id": "entry-1",
        "parentId": None,
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "provider": provider,
            "model": model,
            "usage": {
                "input": input_tokens,
                "output": output_tokens,
                "cacheRead": cache_read,
                "cacheWrite": cache_write,
                "totalTokens": total,
                "cost": {"total": 0.02} if cost is None else cost,
            },
            "timestamp": 1_796_154_831_179,
        },
    }


def _write_lines(path: Path, lines: list[dict | str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for line in lines:
            handle.write((line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n")


def test_summarize_buckets_by_local_day_and_cache_hit_rate(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    now = datetime(2027, 1, 1, 10, 0, tzinfo=UTC8)
    # 今天（本地）两条：一条 UTC 同一天，一条 UTC 还是 12-31 但本地已是 01-01 00:30
    _write_lines(
        root / "proj-a" / "s1.jsonl",
        [
            {"type": "session", "id": "s1", "timestamp": "2026-12-01T00:00:00.000Z"},
            _assistant("2027-01-01T01:00:00.000Z", input_tokens=100, output_tokens=50, cache_read=300, cache_write=10, total=460, cost={"total": 0.02}),
            _assistant("2026-12-31T16:30:00.000Z", model="m2", provider="p2", input_tokens=200, output_tokens=20, cache_read=200, total=420, cost=0.03),
            "not json at all",
            {"type": "message", "message": {"role": "user", "content": "hi"}},
        ],
    )
    # 5 天前（窗口内）与 40 天前（窗口外）
    _write_lines(
        root / "proj-b" / "s2.jsonl",
        [
            _assistant("2026-12-27T02:00:00.000Z", input_tokens=400, output_tokens=100, cache_read=0, total=500, cost=0.05),
            _assistant("2026-11-22T02:00:00.000Z", input_tokens=1000, output_tokens=1, cache_read=0, total=1001, cost=1.0),
        ],
    )
    # _trash 里的不算
    _write_lines(root / "_trash" / "dead.jsonl", [_assistant("2027-01-01T01:00:00.000Z")])

    summary = usage_mod.summarize_usage(root, days=30, now=now, tz=UTC8)

    assert summary["startDate"] == "2026-12-03"
    assert summary["endDate"] == "2027-01-01"
    today = summary["today"]
    assert today["date"] == "2027-01-01"
    assert (today["input"], today["output"], today["cacheRead"], today["cacheWrite"]) == (300, 70, 500, 10)
    assert today["totalTokens"] == 880
    assert today["messages"] == 2
    assert today["cost"] == 0.05
    assert today["cacheHitRate"] == 0.625  # 500 / (300 + 500)

    overall = summary["range"]
    assert overall["messages"] == 3  # 40 天前那条不在窗口里
    assert overall["input"] == 700
    assert overall["output"] == 170
    assert overall["cost"] == 0.1
    assert overall["cacheHitRate"] == round(500 / 1200, 4)

    by_day = summary["byDay"]
    assert len(by_day) == 30
    assert by_day[0]["date"] == "2026-12-03"
    assert by_day[-1]["date"] == "2027-01-01"
    assert by_day[-1]["totalTokens"] == 880
    assert next(row for row in by_day if row["date"] == "2026-12-27")["totalTokens"] == 500

    by_model = summary["byModel"]
    assert [(row["provider"], row["model"]) for row in by_model] == [("bailian", "qwen3.8-flash"), ("p2", "m2")]
    assert by_model[0]["totalTokens"] == 960

    wider = usage_mod.summarize_usage(root, days=60, now=now, tz=UTC8)
    assert wider["range"]["messages"] == 4


def test_scan_skips_undated_entries_and_empty_root(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    undated = _assistant("2027-01-01T01:00:00.000Z")
    undated["timestamp"] = None
    undated["message"]["timestamp"] = None
    _write_lines(root / "x" / "a.jsonl", [undated, "   ", "[]"])

    scan = usage_mod.scan_usage(root)
    assert scan.files == 1
    assert scan.records == []
    assert scan.skipped == 1

    empty = usage_mod.summarize_usage(tmp_path / "does-not-exist", days=7, tz=UTC8)
    assert empty["range"]["messages"] == 0
    assert empty["today"]["cacheHitRate"] is None
    assert len(empty["byDay"]) == 7
    assert all(row["totalTokens"] == 0 for row in empty["byDay"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_usage_routes_summary_export_and_validation(
    client: TestClient,
    auth_headers: dict[str, str],
    dirs: dict[str, Path],
) -> None:
    _write_lines(
        dirs["sessions"] / "proj" / "now.jsonl",
        [
            _assistant(_now_iso(), input_tokens=11, output_tokens=7, cache_read=89, total=107, cost={"total": 0.001}),
            _assistant(_now_iso(), input_tokens=1, output_tokens=1, cache_read=0, total=2, cost=0.0),
        ],
    )

    response = client.get("/api/usage/summary", params={"days": 7}, headers=auth_headers)
    assert response.status_code == 200
    summary = response.json()
    assert summary["days"] == 7
    assert summary["today"]["messages"] == 2
    assert summary["today"]["input"] == 12
    assert summary["today"]["cacheRead"] == 89
    assert summary["today"]["totalTokens"] == 109
    assert len(summary["byDay"]) == 7
    assert summary["scan"]["files"] == 1

    csv_response = client.get("/api/usage/export", params={"days": 7, "format": "csv"}, headers=auth_headers)
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert f"pimac-usage-{summary['endDate']}.csv" in csv_response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(csv_response.text)))
    assert len(rows) == 7
    assert rows[-1]["date"] == summary["endDate"]
    assert rows[-1]["totalTokens"] == "109"
    assert rows[0]["cacheHitRate"] == ""

    json_response = client.get("/api/usage/export", params={"days": 7, "format": "json"}, headers=auth_headers)
    assert json_response.status_code == 200
    exported = json_response.json()
    assert exported["byDay"] == summary["byDay"]
    assert exported["range"] == summary["range"]

    bad = client.get("/api/usage/export", params={"format": "xml"}, headers=auth_headers)
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "BAD_REQUEST"

    anonymous = client.get("/api/usage/summary")
    assert anonymous.status_code == 401
