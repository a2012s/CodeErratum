"""Turn human-accepted true positives into regression cases and candidate rules.

``suggest.py`` closes the false-positive direction ("stop reporting this junk").
This module closes the opposite direction, the one that actually prevents a
confirmed bug from recurring: each accepted finding becomes a traceable
regression card plus an optional pytest skeleton, and repeated accepted
(category, scope) patterns become candidate house rules.

Contracts:

* **append-only and idempotent** — existing regression cards and rules are kept
  verbatim; a finding already recorded is never added twice.
* **skeletons skip, never fail** — a generated test is a placeholder with
  ``pytest.skip`` until a human replaces it with a real assertion. Shipping a
  red test suite as "closure" would be worse than no closure at all.
* **no silent truncation** — rule appends go through ``suggest.append_rules``,
  which refuses over-budget writes instead of producing a block the loader cuts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .suggest import append_rules, scope_of

REGRESSIONS_FILE = ".codeerratum/regressions.md"
_MARKER = "<!-- regress:{} -->"
_SAFE_IDENT = re.compile(r"[^0-9a-zA-Z_]")


def _slug(finding_id: str) -> str:
    slug = _SAFE_IDENT.sub("_", finding_id)[:16]
    return f"r_{slug}" if slug and slug[0].isdigit() else slug


def _one_line(text: str, limit: int = 300) -> str:
    return " ".join(str(text or "").split())[:limit]


def _doc_line(text: object, limit: int = 300) -> str:
    """One line safe to embed inside a triple-double-quoted docstring."""
    return _one_line(str(text or ""), limit).replace("\\", "\\\\").replace('"""', "'''")


def render_case(row: dict[str, Any]) -> str:
    fid = str(row.get("id") or "")
    return (
        f"## 回归用例 `{fid[:12]}` {_MARKER.format(fid)}\n\n"
        f"- 文件：`{row.get('file') or '未知'}`\n"
        f"- 分类 / 严重度：`{row.get('category') or '未知'}` / `{row.get('severity') or '未知'}`\n"
        f"- 确认的问题：{_one_line(row.get('claim'))}\n"
        f"- 人工依据：{_one_line(row.get('rejection_reason')) or '（无备注）'}\n"
        "- [ ] 补最小复现断言\n"
        "- [ ] 固化为自动化用例\n"
        "- [ ] 关联新规则或逃逸缺陷编号\n"
    )


def render_pytest(row: dict[str, Any]) -> str:
    """A ruff-clean, skipped test skeleton for one accepted finding."""
    fid = str(row.get("id") or "")
    claim = _doc_line(row.get("claim"), 200)
    file = _doc_line(row.get("file"), 120)
    category = _doc_line(row.get("category"), 60)
    file_raw = _one_line(row.get("file"), 120)
    category_raw = _one_line(row.get("category"), 60)
    skip_message = f"把最小复现断言写进这里：{file_raw or '目标模块'} / {category_raw or '缺陷'}"
    return (
        f'"""Regression skeleton for finding {_doc_line(fid[:12], 12)}.\n\n'
        f"Confirmed defect: {claim}\n"
        f"Location: {file} | category: {category}\n"
        '"""\n\n'
        "import pytest\n\n\n"
        f"def test_regression_{_slug(fid)}():\n"
        f"    pytest.skip({skip_message!r})\n"
    )


def skeleton_filename(row: dict[str, Any]) -> str:
    return f"test_regression_{_slug(str(row.get('id') or ''))}.py"


def append_cases(path: Path, cases: list[dict[str, Any]]) -> tuple[int, int]:
    """Append new regression cards; returns (added, skipped_existing).

    Diverges from ``suggest.plan_append`` on purpose: cards are keyed by finding
    id, so a shared file never needs a single character budget that would let
    the loader truncate older cases.
    """
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    known = set(_marker_ids(existing))
    fresh = [c for c in cases if str(c.get("id") or "") not in known]
    if not fresh:
        return 0, len(cases)
    path.parent.mkdir(parents=True, exist_ok=True)
    block = ("# 回归用例账本\n\n" if not existing.strip() else "") + "\n".join(
        render_case(c) for c in fresh
    )
    with path.open("a", encoding="utf-8") as fh:
        if existing.strip() and not existing.endswith("\n"):
            fh.write("\n")
        fh.write(block)
    return len(fresh), len(cases) - len(fresh)


def _marker_ids(text: str) -> list[str]:
    return re.findall(r"<!-- regress:([^ ]+) -->", text)


def write_test_skeletons(tests_dir: Path, cases: list[dict[str, Any]]) -> tuple[int, int]:
    """Write one pytest skeleton per case; never overwrite an existing file."""
    tests_dir.mkdir(parents=True, exist_ok=True)
    added = 0
    skipped = 0
    for row in cases:
        path = tests_dir / skeleton_filename(row)
        if path.exists():
            skipped += 1
            continue
        path.write_text(render_pytest(row), encoding="utf-8")
        added += 1
    return added, skipped


def build_accepted_rules(rows: list[dict[str, Any]], min_count: int = 2) -> list[dict[str, Any]]:
    """Aggregate repeated confirmed defects into candidate house rules."""
    buckets: dict[tuple[str, str], int] = {}
    for row in rows:
        scope = scope_of(str(row.get("file") or ""))
        category = str(row.get("category") or "")
        if not scope or not category:
            continue
        key = (scope, category)
        buckets[key] = buckets.get(key, 0) + 1
    out = [
        {
            "scope": scope,
            "category": category,
            "count": count,
            # Deliberately count-free: the line stays identical as more findings
            # confirm the same pattern, so re-running is idempotent instead of
            # appending "confirmed 2 times", "confirmed 3 times", ...
            "rule": (
                f"- {scope}/ 下的 {category} 类问题已被人工多次确认真 bug："
                "审查时优先检查，并把复现条件固化为回归用例。"
            ),
        }
        for (scope, category), count in buckets.items()
        if count >= min_count
    ]
    out.sort(key=lambda s: (-s["count"], s["scope"], s["category"]))
    return out


def append_accepted_rules(path: Path, rules: list[str]) -> tuple[int, int]:
    """Append candidate rules with the same append-only / refuse-overflow contract."""
    return append_rules(path, rules, heading="## regress 追加（已确认缺陷）")
