"""Zero-config delegation: prepare review prompts, commit host-model findings.

A coding agent (Claude Code, Codex, Cursor) already has a paid model and its own
authentication. Requiring a second API key just to run CodeErratum was the single
biggest conversion wall. Delegation splits the pipeline at the provider boundary:

    prepare_review()  -> run dir + one prompt per unit, NO model call, NO config
    (host agent fills LLMReview with its own model)
    commit_review()   -> validate anchors, cluster, render, persist feedback

Every other guarantee of a normal run still holds: the model output is parsed
against the same closed schema, anchors are validated against the diff revision,
duplicates and malformed items are dropped with reasons, and the run ledger is
written in the same order resume expects. What is intentionally absent is the
falsification round and multi-model comparison — delegation is one reviewer, so
it is honest about that in the report notes.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .context import build_context
from .evidence import collect_static, known_facts_block
from .i18n import t
from .ingest import (
    DiffError,
    get_commit,
    get_diff,
    is_git_repo,
    new_side_sources,
    normalize_whitespace,
    snapshot_diff,
    split_diff,
    wants_full_worktree,
)
from .models import Finding, FindingCollection, ReviewUnit
from .pipeline import (
    STATE_DIR,
    NoChanges,
    NotARepository,
    ReviewOutcome,
    atomic_write_text,
    is_non_code_unit,
    prioritize,
    store_for,
    write_run_ledger,
)
from .providers.base import schema_to_json_schema
from .review import LLMReview, convert_findings
from .review.executor import (
    _diags_in_ranges,
    _fence,  # noqa: F401 - re-exported for tests that check fence adaptive behaviour
    build_messages,
    excerpt_ranges,
    language_directive,
    review_max_tokens,
)
from .spec import detect as detect_spec_level


class DelegationError(Exception):
    """A delegation request cannot be fulfilled (bad run id, bad payload)."""


@dataclass
class PreparedReview:
    run_id: str
    run_dir: Path
    repo_root: Path
    units: list[dict] = field(default_factory=list)
    commit: str = ""
    spec_level: str = "L1"
    spec_level_reason: str = ""
    house_rules: str = ""
    house_rules_sha: str = ""
    house_rules_chars: int = 0
    house_rules_source: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "run_dir": str(self.run_dir),
            "commit": self.commit,
            "spec_level": self.spec_level,
            "units": self.units,
            "notes": self.notes,
        }


def prepare_review(
    repo_root: Path,
    diff_spec: str = "HEAD~1",
    paths: str = "",
    whitespace: str = "keep",
    max_units: int | None = None,
    include_non_code: bool = False,
    house_rules: str = "",
    progress: Callable[[str], None] | None = None,
) -> PreparedReview:
    """Split the diff and build one self-contained prompt per unit.

    No config file, no env var, no provider is touched. The prompt is the exact
    one a normal review would send, so findings committed later are indistinguishable
    from findings produced by a configured provider — except that they arrived
    from the host agent's own model.
    """
    emit = progress or (lambda _msg: None)
    repo_root = repo_root.resolve()
    mode = normalize_whitespace(whitespace)
    spec = (diff_spec or "HEAD").strip()
    snapshot = wants_full_worktree(spec, repo_root)
    if not snapshot and not is_git_repo(repo_root):
        raise NotARepository(t("server.not_a_repo", path=repo_root, spec=spec))

    try:
        diff_text = (
            snapshot_diff(repo_root, paths=paths, whitespace=mode)
            if snapshot
            else get_diff(spec, repo_root, paths=paths, whitespace=mode)
        )
    except DiffError as exc:
        raise NoChanges(str(exc)) from exc
    if not diff_text.strip():
        raise NoChanges("No changes in diff. Nothing to review.")

    run_id = uuid.uuid4().hex[:12]
    run_dir = repo_root / STATE_DIR / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(run_dir / "input.diff", diff_text)

    sources: dict[str, str] = {}
    if not snapshot:
        try:
            sources = new_side_sources(spec, repo_root, paths=paths)
        except DiffError:
            pass

    notices: list[str] = []
    units = split_diff(diff_text, repo_root, notices=notices, sources=sources)
    if not include_non_code:
        units = [u for u in units if not is_non_code_unit(u)]
    if not units:
        import shutil

        shutil.rmtree(run_dir, ignore_errors=True)
        raise NoChanges("No reviewable units found.")

    # Reuse the same budget semantics as a normal run: None = auto, 0 = all.
    budget = (
        min(len(units), 60) if max_units is None else (len(units) if max_units == 0 else max_units)
    )
    selected = prioritize(units)[:budget]
    emit(f"Prepared {len(selected)} review unit(s)")

    rules_text = house_rules.strip()
    rules_sha = ""
    if not rules_text:
        local_rules = repo_root / ".codeerratum" / "rules.md"
        if local_rules.exists():
            rules_text = local_rules.read_text(encoding="utf-8", errors="replace")
            import hashlib

            rules_sha = hashlib.sha256(rules_text.encode()).hexdigest()[:16]

    scan = (repo_root / "src") if (repo_root / "src").is_dir() else None
    spec_level, spec_reason = detect_spec_level(repo_root, scan=scan)

    payload_units: list[dict] = []
    lang_directive = language_directive("en")
    for unit in selected:
        source_text = (sources or {}).get(unit.primary_file)
        if source_text is None:
            source_text = (repo_root / unit.primary_file).read_text(
                encoding="utf-8", errors="replace"
            )
        source_lines = source_text.splitlines(keepends=True)
        ctx = build_context(unit, repo_root, sources)
        diags = collect_static(unit.primary_file, repo_root) if not sources else []
        ranges = excerpt_ranges(unit, len(source_lines), ctx.get("enclosing_range"))
        relevant = _diags_in_ranges(diags, unit.primary_file, ranges)
        messages = build_messages(
            unit,
            source_lines,
            enclosing_span=ctx.get("enclosing_range"),
            callers=ctx["callers"],
            caller_details=ctx.get("caller_snippets"),
            known_facts=known_facts_block(relevant),
            house_rules=rules_text,
        )
        if lang_directive:
            # Keep the system message identical to a normal run's contract.
            messages[0]["content"] += "\n\n" + lang_directive
        # Let the host agent know exactly which line changed, so it does not
        # have to guess the anchor while reading a big excerpt. ``new_start``
        # is the context-window start, not the changed line: citing it produces
        # an anchor_mismatch even when the model reported the right defect.
        from .ingest import changed_lines_of

        first_changed = next((line for line, _text in changed_lines_of(unit)), 1)
        payload_units.append(
            {
                "unit_id": unit.unit_id,
                "file": unit.primary_file,
                "symbol": unit.symbol,
                "language": unit.language,
                "messages": messages,
                "schema": schema_to_json_schema(LLMReview),
                "anchor_hint": first_changed,
                "max_tokens": review_max_tokens(),
                "risk_tags": unit.risk_tags,
            }
        )

    prepared = PreparedReview(
        run_id=run_id,
        run_dir=run_dir,
        repo_root=repo_root,
        units=payload_units,
        commit=get_commit(repo_root),
        spec_level=spec_level,
        spec_level_reason=spec_reason,
        house_rules=rules_text,
        house_rules_sha=rules_sha,
        house_rules_chars=len(rules_text),
        house_rules_source=".codeerratum/rules.md" if rules_sha else "",
        notes=notices,
    )
    atomic_write_text(
        run_dir / "delegation.json",
        json.dumps(prepared.to_dict(), ensure_ascii=False, indent=2),
    )
    atomic_write_text(
        run_dir / "run_meta.json",
        json.dumps(
            {
                "diff_spec": spec,
                "snapshot": snapshot,
                "mode": "delegated",
                "paths": paths,
                "whitespace": mode,
                "max_units": max_units,
                "include_non_code": include_non_code,
                "max_tokens": review_max_tokens(),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    atomic_write_text(
        run_dir / "units.json",
        json.dumps([u.model_dump() for u in selected], ensure_ascii=False, indent=2),
    )
    return prepared


def commit_review(
    repo_root: Path,
    run_id: str,
    reviews: dict[str, dict],
    out: Path | None = None,
) -> ReviewOutcome:
    """Validate and persist findings produced by the host agent's model.

    ``reviews`` maps ``unit_id -> LLMReview-shaped dict``. Missing units are
    treated as "no findings" (a model is allowed to report nothing). Unknown unit
    ids are rejected rather than silently dropped: a typo in the host's payload
    must not read as a clean review.
    """
    repo_root = repo_root.resolve()
    run_dir = repo_root / STATE_DIR / "runs" / run_id
    delegation_path = run_dir / "delegation.json"
    if not delegation_path.exists():
        raise DelegationError(f"run {run_id} has no delegation payload")
    payload = json.loads(delegation_path.read_text(encoding="utf-8"))
    known = {u["unit_id"]: u for u in payload["units"]}
    unknown = set(reviews) - set(known)
    if unknown:
        raise DelegationError(f"unknown unit: {sorted(unknown)[0]}")

    units_by_id = {
        u.unit_id: u
        for u in (
            ReviewUnit.model_validate(x)
            for x in json.loads((run_dir / "units.json").read_text(encoding="utf-8"))
        )
    }
    all_findings: list[Finding] = []
    rejected: list[dict] = []
    calls: list[dict] = []
    for unit_id in known:
        if unit_id not in reviews:
            continue
        try:
            review = LLMReview.model_validate(reviews[unit_id])
        except Exception as exc:  # noqa: BLE001 - report as a rejected unit, not a crash
            rejected.append(
                {"unit_id": unit_id, "reason": "invalid_review", "error": str(exc)[:300]}
            )
            continue
        unit = units_by_id.get(unit_id)
        if unit is None:
            continue
        source_text = (repo_root / unit.primary_file).read_text(encoding="utf-8", errors="replace")
        findings, drops = convert_findings(
            review, unit, source_text.splitlines(keepends=True), run_id
        )
        all_findings.extend(findings)
        rejected.extend(drops)
        calls.append(
            {
                "unit_id": unit_id,
                "model_id": "host-agent",
                "usage": {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0},
                "latency_ms": 0,
                "delegated": True,
            }
        )

    spec_level, spec_reason = payload.get("spec_level", "L1"), payload.get("spec_level_reason", "")
    collection = FindingCollection(
        run_id=run_id,
        repo=str(repo_root),
        commit=payload.get("commit") or get_commit(repo_root),
        model_id="host-agent",
        spec_level=spec_level,
        spec_level_reason=spec_reason,
        mode="delegated",
        reviewer_models=["host-agent"],
        findings=all_findings,
        rejected=rejected,
        comparison={
            "delegated": True,
            "reviewed_units": len(calls),
            "note": "Single reviewer; no falsification round or cross-model comparison.",
        },
    )
    collection.house_rules_sha = payload.get("house_rules_sha", "")
    collection.house_rules_chars = payload.get("house_rules_chars", 0)
    collection.house_rules_source = payload.get("house_rules_source", "")
    collection.notes = list(payload.get("notes") or []) + [
        "Delegated run: findings came from the host agent's model, not a configured provider."
    ]

    # A relative --out belongs to the repository under review, not to wherever the
    # host agent happens to be sitting: `--repo` exists precisely because the two
    # differ, and execute_review already resolves it this way.
    out_path = None if out is None else (out if out.is_absolute() else repo_root / out)
    ts = datetime.now(UTC).isoformat(timespec="seconds")
    markdown = write_run_ledger(run_dir, collection, calls, [], ts, out_path)
    store = store_for(repo_root)
    store.save_run(collection, ts)
    store.save_comparison(collection, ts)

    return ReviewOutcome(
        run_id=run_id,
        run_dir=run_dir,
        collection=collection,
        units_total=len(units_by_id),
        units_selected=len(calls),
        units=list(units_by_id.values()),
        calls=calls,
        diags=[],
        markdown=markdown,
        out_path=out_path,
        created_at=ts,
    )
