"""MCP server over stdio — lets a coding agent call the reviewer as a tool.

Design notes that are not obvious from the protocol spec:

* One JSON object per line, no batching and no concurrency. Every tool call blocks
  the client anyway, and a single loop means no interleaved writes.
* Nothing but protocol messages may reach stdout. Progress and warnings go to
  stderr, because the client parses stdout as JSON and one stray line kills the
  session.
* ``review_diff`` is allowed to take a minute. The caller is an agent that can wait,
  which is exactly why this interface is better than asking a human to run the CLI.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import IO, Any

from ..delegation import DelegationError, commit_review, prepare_review
from ..pipeline import (
    ConfigError,
    DiffFailed,
    NoChanges,
    NotARepository,
    execute_review,
    find_repo_root,
    store_for,
)

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict] = [
    {
        "name": "delegate_prepare",
        "description": (
            "Zero-config first half of a review: split the diff and return one exact "
            "review prompt per unit, WITHOUT calling any model or requiring an API key. "
            "Fill each unit's LLMReview schema with YOUR OWN model, then call "
            "delegate_commit with {unit_id: review} to get the work order."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repository absolute path."},
                "diff": {"type": "string", "description": "Git revspec. Default HEAD~1."},
                "paths": {"type": "string", "description": "Git pathspec to narrow the diff."},
                "whitespace": {
                    "type": "string",
                    "enum": ["keep", "eol", "change", "all"],
                    "default": "keep",
                },
                "max_units": {
                    "type": "integer",
                    "description": "0 = every unit; omit = auto cap (60).",
                },
                "include_non_code": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "delegate_commit",
        "description": (
            "Second half of a delegated review. Takes {unit_id: LLMReview} produced by "
            "the host agent's own model, validates anchors against the diff revision, "
            "clusters findings and writes the same work order + feedback ledger a "
            "normal review produces."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repository absolute path."},
                "run_id": {"type": "string", "description": "run_id from delegate_prepare."},
                "reviews": {
                    "type": "object",
                    "description": "Map of unit_id -> LLMReview object (findings + summary).",
                    "additionalProperties": {"type": "object"},
                },
            },
            "required": ["run_id", "reviews"],
        },
    },
    {
        "name": "review_diff",
        "description": (
            "Review a git diff and return an executable work order (markdown). "
            "Use this after generating or changing code. Findings carry a verbatim "
            "anchor, an evidence grade and an acceptance command."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "diff": {
                    "type": "string",
                    "description": "Git revspec, e.g. HEAD~1, main...feature. Default HEAD~1.",
                },
                "repo": {
                    "type": "string",
                    "description": "Absolute path to the repository. Default: the server's cwd.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["quick", "dual", "committee"],
                    "description": "quick = one model; dual = two vendors plus falsification.",
                },
                "author_model": {
                    "type": "string",
                    "description": (
                        "Model id that wrote the diff. It is excluded from every review "
                        "seat (scanner, verifier and falsifier)."
                    ),
                },
                "paths": {
                    "type": "string",
                    "description": "Git pathspec narrowing the diff, e.g. src/api.",
                },
                "tiered": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "quick only, off by default: scan every unit with the lightest "
                        "model, then re-review hit units with the strong verifier. "
                        "Costs two models; most runs should leave it off."
                    ),
                },
                "falsify_scope": {
                    "type": "string",
                    "enum": ["off", "high_risk", "all"],
                    "default": "high_risk",
                    "description": (
                        "Falsification round: off = never; high_risk = only P0/P1 or "
                        "P2 security/memory-safety findings (P3 is never falsified); "
                        "all = every unique finding."
                    ),
                },
                "context_depth": {
                    "type": "string",
                    "enum": ["off", "callees", "signatures", "full"],
                    "default": "off",
                    "description": (
                        "Repository context added to the review prompt: off; callees = "
                        "definitions of functions the changed code calls; full = callees + "
                        "test-file snippets that reference the changed symbol."
                    ),
                },
                "include_non_code": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include docs/config/i18n units in the review.",
                },
                "max_units": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 500,
                    "description": (
                        "Units to review. Omit for auto (every unit when the diff is "
                        "small, else the 60 highest-risk). Pass 0 for every unit."
                    ),
                },
                "token_budget": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Fuse the run once this many tokens are spent; the work order "
                        "then covers what finished. Omit for $CODEERRATUM_TOKEN_BUDGET, "
                        "pass 0 for no cap. max_units caps breadth, this caps spend."
                    ),
                },
                "whitespace": {
                    "type": "string",
                    "enum": ["keep", "eol", "change", "all"],
                    "default": "keep",
                    "description": (
                        "Ignore whitespace in the diff. keep is the default; eol ignores "
                        "trailing spaces; change/all ignore more, but step down to eol for "
                        "indentation-sensitive files."
                    ),
                },
                "house_rules": {
                    "type": "string",
                    "description": (
                        "Project conventions appended to the system prompt, e.g. "
                        "'we do not use type hints'. Cannot override output format."
                    ),
                },
                "format": {
                    "type": "string",
                    "enum": ["markdown", "summary"],
                    "description": (
                        "markdown (default) returns the work order; summary returns counts."
                    ),
                },
            },
        },
    },
    {
        "name": "list_runs",
        "description": "List previous review runs with counts and timestamps.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
            },
        },
    },
    {
        "name": "get_finding",
        "description": (
            "Fetch one finding by id (or id prefix) with its current accept/reject status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "finding_id": {"type": "string", "description": "Finding id or unique prefix."},
                "repo": {"type": "string", "description": "Absolute path to the repository."},
            },
            "required": ["finding_id"],
        },
    },
    {
        "name": "accept_finding",
        "description": (
            "Mark a finding accepted after its fix and acceptance command were verified. "
            "Idempotent: accepting an already accepted finding succeeds."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "finding_id": {"type": "string", "description": "Finding id or unique prefix."},
                "repo": {"type": "string", "description": "Absolute path to the repository."},
            },
            "required": ["finding_id"],
        },
    },
    {
        "name": "reject_finding",
        "description": (
            "Mark a finding rejected with a reason (false positive, duplicate, invalid). "
            "Idempotent: rejecting an already rejected finding succeeds."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "finding_id": {"type": "string", "description": "Finding id or unique prefix."},
                "reason": {
                    "type": "string",
                    "description": "Why it is not a real defect. Required for stats.",
                },
                "repo": {"type": "string", "description": "Absolute path to the repository."},
            },
            "required": ["finding_id", "reason"],
        },
    },
    {
        "name": "reconcile_report",
        "description": (
            "Read a report's 执行结果 table and write its accepted/rejected verdicts back "
            "into the feedback store. Re-resolved by finding id; the last row wins."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report": {
                    "type": "string",
                    "description": (
                        "Report path. Relative paths resolve against the repository. "
                        "Default erratumReview.md."
                    ),
                },
                "repo": {"type": "string", "description": "Absolute path to the repository."},
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "Report what would change without writing statuses.",
                },
            },
        },
    },
    {
        "name": "get_stats",
        "description": (
            "Read acceptance rate with its Wilson 95% CI, escape defect rate "
            "(escaped / known true defects, also with CI and unclosed count), "
            "per-category counts, per-model assertions and machine-drop reasons "
            "for this repository. Rates backed by fewer than 30 samples are "
            "placeholders, not conclusions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."}
            },
        },
    },
    {
        "name": "check_docs_drift",
        "description": (
            "Compare the saved signature baseline against the current code and report "
            "modules/symbols whose public surface changed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."}
            },
        },
    },
    {
        "name": "regress_accepted",
        "description": (
            "Close the true-bug loop: turn human-accepted findings into append-only, "
            "idempotent regression cards (.codeerratum/regressions.md), optional "
            "pytest.skip skeletons and candidate house rules for repeated "
            "(directory, category) patterns. Preview by default; pass write, "
            "tests_dir or append_rules to modify files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."},
                "write": {
                    "type": "boolean",
                    "default": False,
                    "description": "Append regression cards to .codeerratum/regressions.md.",
                },
                "tests_dir": {
                    "type": "string",
                    "description": (
                        "Also write one pytest.skip skeleton per case into this "
                        "directory; relative paths resolve against the repository. "
                        "Existing files are never overwritten."
                    ),
                },
                "append_rules": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Append candidate house rules for patterns confirmed at least "
                        "min_count times to .codeerratum/rules.md."
                    ),
                },
                "min_count": {
                    "type": "integer",
                    "minimum": 2,
                    "default": 2,
                    "description": "Confirmations needed before a pattern becomes a rule.",
                },
            },
        },
    },
    {
        "name": "record_escape",
        "description": (
            "Record a real defect that escaped review and reached prod/test/user, "
            "optionally linked to an existing finding id. Track it until "
            "close_escape attaches the new rule or regression case."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."},
                "claim": {
                    "type": "string",
                    "description": "What went wrong. Required unless finding is given.",
                },
                "finding": {
                    "type": "string",
                    "description": (
                        "Optional finding id or unique prefix to link; claim, file and "
                        "category are inherited when omitted."
                    ),
                },
                "source": {
                    "type": "string",
                    "enum": ["prod", "test", "user"],
                    "default": "prod",
                },
                "file": {"type": "string", "description": "Related file path."},
                "category": {"type": "string", "description": "Defect category."},
                "rule": {"type": "string", "description": "Existing rule path already added."},
                "regression": {
                    "type": "string",
                    "description": "Existing regression case path already added.",
                },
            },
        },
    },
    {
        "name": "close_escape",
        "description": (
            "Attach the new rule and/or regression case that closes an escaped defect. "
            "Pass at least one of rule or regression; omitted fields keep their "
            "previous value."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to the repository."},
                "defect_id": {"type": "string", "description": "Escape defect id."},
                "rule": {"type": "string", "description": "New rule or rule file path."},
                "regression": {
                    "type": "string",
                    "description": "New regression case file path.",
                },
            },
            "required": ["defect_id"],
        },
    },
]


def _text(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _error(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _root(args: dict) -> Path:
    """Explicit argument wins; then --repo from the CLI; then the process cwd."""
    candidate = args.get("repo") or os.environ.get("CODEERRATUM_MCP_REPO") or "."
    return find_repo_root(Path(candidate))


def _as_bool(value: Any, default: bool) -> bool:
    """Coerce a schema-declared boolean without trusting the client's typing.

    ``"false"`` is a truthy string in Python; a client that sends JSON strings
    for booleans would silently flip tiered/include_non_code to True.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
    return default


def _as_int(
    value: Any, default: int, minimum: int | None = None, maximum: int | None = None
) -> int:
    """Coerce an integer argument and clamp it to the advertised schema range.

    ``LIMIT -1`` in SQLite means "unbounded", so an unclamped negative limit
    silently returned every row instead of the promised page.
    """
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _tool_review_diff(args: dict) -> dict:
    try:
        outcome = execute_review(
            _root(args),
            diff_spec=str(args.get("diff") or "HEAD~1"),
            mode=str(args.get("mode") or ""),
            # Omission means auto, the same 60-unit gate the CLI and schema
            # promise; 0 still means "review everything". A hardcoded 10 here
            # silently reviewed a sixth of the diff through MCP only.
            max_units=(
                _as_int(args["max_units"], 0, minimum=0, maximum=500)
                if args.get("max_units") is not None
                else None
            ),
            # Omission stays omission so the pipeline can fall back to the env var;
            # 0 means "no cap", which is not the same thing as unset.
            token_budget=(
                _as_int(args["token_budget"], 0, minimum=0)
                if args.get("token_budget") is not None
                else None
            ),
            whitespace=str(args.get("whitespace") or "keep"),
            house_rules=str(args.get("house_rules") or ""),
            author_model=str(args.get("author_model") or "") or None,
            paths=str(args.get("paths") or ""),
            tiered=_as_bool(args.get("tiered"), False),
            falsify_scope=str(args.get("falsify_scope") or ""),
            context_depth=str(args.get("context_depth") or ""),
            include_non_code=_as_bool(args.get("include_non_code"), False),
        )
    except NoChanges as exc:
        return _text(f"没有可审查的变更：{exc}")
    except (NotARepository, ConfigError, DiffFailed) as exc:
        return _error(str(exc))

    if (args.get("format") or "markdown") == "summary":
        return _text(json.dumps(outcome.summary(), ensure_ascii=False, indent=2))
    trailer = f"\n\n---\n运行产物：`{outcome.run_dir}`"
    return _text(outcome.markdown + trailer)


def _tool_list_runs(args: dict) -> dict:
    limit = _as_int(args.get("limit"), 20, minimum=1, maximum=200)
    rows = store_for(_root(args)).list_runs(limit=limit)
    if not rows:
        return _text("还没有运行记录。")
    return _text(json.dumps(rows, ensure_ascii=False, indent=2))


def _resolve_finding(store, raw_id: str) -> tuple[dict | None, str | None]:
    """Resolve an exact id or a unique prefix without guessing between matches."""
    return store.resolve_finding(raw_id)


def _tool_get_finding(args: dict) -> dict:
    finding_id = str(args.get("finding_id") or "")
    if not finding_id:
        return _error("finding_id is required")
    row, problem = _resolve_finding(store_for(_root(args)), finding_id)
    if problem:
        return _error(problem)
    return _text(json.dumps(row, ensure_ascii=False, indent=2))


def _set_finding_status(args: dict, status: str, reason: str = "") -> dict:
    finding_id = str(args.get("finding_id") or "")
    if not finding_id:
        return _error("finding_id is required")
    store = store_for(_root(args))
    row, problem = _resolve_finding(store, finding_id)
    if problem:
        return _error(problem)
    previous = row["status"]
    if not store.set_status(row["id"], status, reason):
        return _error(f"finding {row['id']} disappeared before the status update")
    payload = {
        "id": row["id"],
        "status": status,
        "previous_status": previous,
        "reason": reason,
    }
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_accept_finding(args: dict) -> dict:
    return _set_finding_status(args, "accepted")


def _tool_reject_finding(args: dict) -> dict:
    reason = str(args.get("reason") or "").strip()
    if not reason:
        return _error("reason is required: a rejection without a reason pollutes the stats")
    return _set_finding_status(args, "rejected", reason)


def _tool_reconcile_report(args: dict) -> dict:
    from ..report.outcomes import apply_outcomes, parse_outcomes

    root = _root(args)
    raw_path = str(args.get("report") or "erratumReview.md")
    report = Path(raw_path)
    if not report.is_absolute():
        report = root / report
    if not report.is_file():
        return _error(f"报告不存在：{report}")
    parsed = parse_outcomes(report.read_text(encoding="utf-8", errors="replace"))
    if not parsed.found_table:
        return _error("报告里没有 `## 执行结果` 表")
    dry_run = bool(args.get("dry_run", False))
    counts = apply_outcomes(store_for(root), parsed.rows, dry_run=dry_run)
    payload = {
        "report": str(report),
        "dry_run": dry_run,
        "counts": counts,
        "problems": parsed.problems,
    }
    if counts["rows"] == 0:
        return _error(json.dumps(payload | {"error": "执行结果表里没有数据行"}, ensure_ascii=False))
    if not dry_run and counts["updated"] == 0 and counts["unmatched"]:
        # A stale or mistyped work order must not look like a closed loop.
        return _error(
            json.dumps(
                payload | {"error": "没有任何编号匹配到本仓库的 finding，请检查报告编号"},
                ensure_ascii=False,
            )
        )
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_get_stats(args: dict) -> dict:
    return _text(json.dumps(store_for(_root(args)).stats(), ensure_ascii=False, indent=2))


def _tool_check_docs_drift(args: dict) -> dict:
    from ..docs import build_index, collect, compare, load_index

    root = _root(args)
    scan = (root / "src") if (root / "src").is_dir() else None
    try:
        modules = collect(root, scan)
    except (NotADirectoryError, OSError) as exc:
        return _error(f"cannot scan sources: {exc}")
    baseline = load_index(root / ".codeerratum" / "docs-index.json")
    if baseline is None:
        return _text("尚无签名基线，先运行 `codeerratum docs`。")
    drifts = compare(baseline, build_index(modules))
    if not drifts:
        return _text("无签名漂移。")
    payload = [
        {
            "kind": d.kind,
            "path": d.path,
            "symbol": d.symbol,
            "detail": d.detail,
            "breaking": d.is_breaking,
        }
        for d in drifts
    ]
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_regress_accepted(args: dict) -> dict:
    from ..pipeline import HOUSE_RULES_FILE
    from ..regress import (
        REGRESSIONS_FILE,
        append_accepted_rules,
        append_cases,
        build_accepted_rules,
        render_case,
        write_test_skeletons,
    )
    from ..review import MAX_HOUSE_RULES_CHARS

    root = _root(args)
    rows = store_for(root).accepted_rows()
    if not rows:
        return _text("暂无已采纳 finding。先用 accept_finding 或 reject_finding 确认真 bug。")

    write = _as_bool(args.get("write"), False)
    tests_dir = str(args.get("tests_dir") or "").strip()
    append_rules_flag = _as_bool(args.get("append_rules"), False)
    min_count = _as_int(args.get("min_count"), 2, minimum=2, maximum=100)

    if not (write or tests_dir or append_rules_flag):
        cards = [render_case(row) for row in rows[:5]]
        return _text(
            json.dumps(
                {
                    "mode": "preview",
                    "accepted": len(rows),
                    "shown": len(cards),
                    "cards": cards,
                    "hint": (
                        "Call again with write=true, tests_dir and/or "
                        "append_rules=true to modify files."
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    payload: dict[str, Any] = {"mode": "write", "accepted": len(rows)}
    if write:
        path = root / REGRESSIONS_FILE
        try:
            added, dup = append_cases(path, rows)
        except OSError as exc:
            return _error(f"无法写入 {path}: {exc}")
        payload["cards"] = {"added": added, "existing": dup, "path": str(path)}

    if tests_dir:
        target = Path(tests_dir)
        if not target.is_absolute():
            target = root / target
        try:
            added, skipped = write_test_skeletons(target, rows)
        except OSError as exc:
            return _error(f"无法写入 {target}: {exc}")
        payload["tests"] = {"added": added, "skipped": skipped, "path": str(target)}

    if append_rules_flag:
        suggestions = build_accepted_rules(rows, min_count=min_count)
        if not suggestions:
            payload["rules"] = {
                "added": 0,
                "threshold": min_count,
                "note": "暂无达到阈值的确认模式",
            }
        else:
            path = root / HOUSE_RULES_FILE
            try:
                added, overflow = append_accepted_rules(path, [s["rule"] for s in suggestions])
            except OSError as exc:
                return _error(f"无法写入 {path}: {exc}")
            if overflow:
                payload["rules"] = {"added": 0, "overflow": overflow}
                return _error(
                    json.dumps(
                        payload
                        | {
                            "error": (
                                f"{HOUSE_RULES_FILE} 追加后会超出 "
                                f"{MAX_HOUSE_RULES_CHARS} 字符上限约 {overflow} 字；"
                                "未写入，请先精简旧规范。"
                            )
                        },
                        ensure_ascii=False,
                    )
                )
            payload["rules"] = {"added": added, "path": str(path)}
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_record_escape(args: dict) -> dict:
    source = str(args.get("source") or "prod").strip().lower()
    if source not in {"prod", "test", "user"}:
        return _error("source 只能是 prod / test / user")

    store = store_for(_root(args))
    claim = str(args.get("claim") or "").strip()
    file = str(args.get("file") or "").strip()
    category = str(args.get("category") or "").strip()
    finding_raw = str(args.get("finding") or "").strip()
    finding_id: str | None = None
    warning: str | None = None
    if finding_raw:
        row, problem = _resolve_finding(store, finding_raw)
        if problem:
            return _error(problem)
        finding_id = row["id"]
        claim = claim or str(row.get("claim") or "")
        file = file or str(row.get("file") or "")
        category = category or str(row.get("category") or "")
        if row.get("status") != "accepted":
            warning = "关联 finding 尚未 accepted；仍按真缺陷登记。"

    if not claim:
        return _error("claim is required: pass claim or an existing finding id")

    defect_id = store.add_escaped_defect(
        claim=claim,
        source=source,
        file=file,
        category=category,
        finding_id=finding_id,
        rule=str(args.get("rule") or "").strip() or None,
        regression=str(args.get("regression") or "").strip() or None,
    )
    payload: dict[str, Any] = {
        "id": defect_id,
        "source": source,
        "claim": claim,
        "finding_id": finding_id,
        "file": file,
        "category": category,
    }
    if warning:
        payload["warning"] = warning
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_close_escape(args: dict) -> dict:
    defect_id = str(args.get("defect_id") or "").strip()
    if not defect_id:
        return _error("defect_id is required")
    rule = str(args.get("rule") or "").strip()
    regression = str(args.get("regression") or "").strip()
    if not rule and not regression:
        return _error("至少提供 rule 或 regression 之一")
    store = store_for(_root(args))
    if not store.link_escape_closure(defect_id, rule or None, regression or None):
        return _error(f"找不到逃逸缺陷 {defect_id}")
    row = next((d for d in store.escaped_defects() if d["id"] == defect_id), None)
    payload = dict(row) if row else {"id": defect_id}
    payload["closed"] = bool(payload.get("rule") or payload.get("regression"))
    return _text(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_delegate_prepare(args: dict) -> dict:
    try:
        prepared = prepare_review(
            _root(args),
            diff_spec=str(args.get("diff") or "HEAD~1"),
            paths=str(args.get("paths") or ""),
            whitespace=str(args.get("whitespace") or "keep"),
            max_units=(
                _as_int(args["max_units"], 0, minimum=0, maximum=500)
                if args.get("max_units") is not None
                else None
            ),
            include_non_code=_as_bool(args.get("include_non_code"), False),
        )
    except NoChanges as exc:
        return _text(f"没有可审查的变更：{exc}")
    except (NotARepository, DelegationError) as exc:
        return _error(str(exc))
    return _text(
        json.dumps(
            {
                "run_id": prepared.run_id,
                "commit": prepared.commit,
                "units": prepared.units,
                "notes": prepared.notes,
                "instruction": (
                    "For each unit, answer ONLY the JSON object described by `schema`, "
                    "using YOUR OWN model. Then call delegate_commit with "
                    "{run_id, reviews: {unit_id: your_object}}."
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _tool_delegate_commit(args: dict) -> dict:
    run_id = str(args.get("run_id") or "").strip()
    reviews = args.get("reviews")
    if not run_id or not isinstance(reviews, dict):
        return _error("delegate_commit needs run_id and reviews (object keyed by unit id)")
    try:
        outcome = commit_review(_root(args), run_id, reviews)
    except DelegationError as exc:
        return _error(str(exc))
    trailer = f"\n\n---\n运行产物：`{outcome.run_dir}`"
    return _text(outcome.markdown + trailer)


_HANDLERS = {
    "delegate_prepare": _tool_delegate_prepare,
    "delegate_commit": _tool_delegate_commit,
    "review_diff": _tool_review_diff,
    "list_runs": _tool_list_runs,
    "get_finding": _tool_get_finding,
    "accept_finding": _tool_accept_finding,
    "reject_finding": _tool_reject_finding,
    "reconcile_report": _tool_reconcile_report,
    "get_stats": _tool_get_stats,
    "check_docs_drift": _tool_check_docs_drift,
    "regress_accepted": _tool_regress_accepted,
    "record_escape": _tool_record_escape,
    "close_escape": _tool_close_escape,
}


def _ok(request_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _fail(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(request: dict) -> dict | None:
    """Return the response for one request, or None when nothing must be sent."""
    request_id = request.get("id")
    method = request.get("method")

    if request_id is None:
        # Notifications (initialize/initialized, cancelled) never get a response.
        return None

    if method == "initialize":
        from .. import __version__

        return _ok(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "codeerratum", "version": __version__},
                "instructions": (
                    "Call review_diff after writing code. Findings are anchored to exact "
                    "lines and include an acceptance command; do not claim a fix without "
                    "running it."
                ),
            },
        )
    if method == "ping":
        return _ok(request_id, {})
    if method == "tools/list":
        return _ok(request_id, {"tools": TOOLS})
    if method == "tools/call":
        # params extraction lives inside the try: a client that sends
        # params as a string/list must yield a protocol error, not an
        # AttributeError that kills the whole stdio session.
        try:
            params = request.get("params") or {}
            if not isinstance(params, dict):
                return _fail(request_id, -32602, "params must be an object")
            name = params.get("name")
            handler = _HANDLERS.get(name)
            if handler is None:
                return _fail(request_id, -32602, f"unknown tool: {name}")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return _fail(request_id, -32602, "arguments must be an object")
            return _ok(request_id, handler(arguments))
        except Exception as exc:  # noqa: BLE001 - a tool crash must not end the session
            return _ok(request_id, _error(f"{type(exc).__name__}: {exc}"))

    return _fail(request_id, -32601, f"method not supported: {method}")


def _write(stream: IO[str], payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def serve(stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    """Read requests line by line until EOF. Returns a process exit code."""
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    for raw in inp:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            _write(out, _fail(None, -32700, f"parse error: {exc}"))
            continue
        if not isinstance(request, dict):
            _write(out, _fail(None, -32600, "invalid request"))
            continue
        response = handle(request)
        if response is not None:
            _write(out, response)
    return 0
