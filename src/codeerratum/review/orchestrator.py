"""Phase-3 orchestrator — heterogeneous parallel review + aggregation + falsification.

The outer structure stays a fixed, reproducible pipeline (this is an agentic
workflow, not an autonomous agent): all models review in parallel, findings are
clustered, then high-value findings are falsified by a different-vendor model.

Backward compatible: mode='quick' delegates to the single-model review_unit path.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from ..context import (
    anchor_window,
    build_context,
    lookup_names,
    normalize_context_depth,
    related_definitions_block,
)
from ..evidence import collect_static, known_facts_block
from ..i18n import t
from ..models import Finding, FindingCollection, ModelRegistry, ModelSpec, ReviewUnit, Verdict
from ..providers import OpenAICompatProvider, Provider
from .aggregator import agreement, cluster_findings, rank_findings, same_issue
from .executor import UnitCache, render_callers, review_unit
from .falsification import DEFAULT_FALSIFY_SCOPE, falsify_finding, should_falsify


class ReviewCancelled(Exception):
    """The user stopped the run. Distinct from a failure: no error dialog.

    When at least one unit already finished, ``run_review`` returns a partial
    collection marked ``stopped`` instead of raising, so the work already paid
    for is not thrown away. Raising still means "nothing worth keeping".
    """


class _PartialRun:
    """State that must outlive cancelled review tasks.

    Each ``_review_with`` task owns its result dict, and cancellation discards
    it. Mirroring every completed unit into this collector before the next stop
    check is what makes a partial report possible at all.
    """

    def __init__(self) -> None:
        self.per_unit: dict[str, dict[str, list[Finding]]] = {}
        self.rejected: list[dict] = []
        self.calls: list[dict] = []
        self.diags: list[dict] = []
        self.units_done: set[str] = set()
        # tiered verify results that were paid for before a stop landed
        self.verified: list[Finding] = []
        self.verify_scanner: str = ""
        self.verify_verifier: str = ""


def _one_line(text: str) -> str:
    """Keep a full claim intact but flatten embedded newlines into one log frame."""
    return " ".join(text.split())


def _notify(callback: Callable[[], None] | None) -> None:
    """Fire a presentation/durability hook without ever failing the run.

    Both per-unit hooks run inside a paid model call's completion path. A broken
    listener (disk full, dead pipe) looks identical to "the run vanished", so the
    only safe contract is to swallow it loudly on stderr.
    """
    if callback is None:
        return
    try:
        callback()
    except Exception as exc:  # noqa: BLE001 - a failed checkpoint must not kill a paid run
        print(
            f"[orchestrator] unit hook failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


def _parse_snapshot(providers: list) -> tuple[dict[str, int | float | None], list[dict]]:
    """Roll every provider's parse counters into one run-level snapshot.

    Parse health is a hard gate for every mode, not only dual/committee. Quick
    returns early after its own merge, so the rollup cannot live further down
    the multi-model path or the default mode would silently lose it.

    The failure sample is bounded: ``failure_log`` entries already carry at most
    4000 characters of model output, but a run-sized list would still bloat
    ``findings.json``. Aggregates stay exact; samples are the first 50.
    """
    parse_stats: dict[str, int | float | None] = {}
    parse_failures: list[dict] = []
    for provider in providers:
        for key, value in getattr(provider, "parse_stats", {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                parse_stats[key] = parse_stats.get(key, 0) + value
        for failure in getattr(provider, "failure_log", []):
            parse_failures.append(
                failure.model_dump(mode="json") if hasattr(failure, "model_dump") else dict(failure)
            )
    parse_calls = parse_stats.get("calls", 0)
    parse_stats["success_rate"] = (
        round(
            (parse_stats.get("first_try", 0) + parse_stats.get("repaired", 0)) / parse_calls,
            3,
        )
        if parse_calls
        else None
    )
    return parse_stats, parse_failures[:50]


def _failure_text(exc: Exception, provider: Provider) -> str:
    """Turn a transport exception into something a log line can explain.

    ``ReadTimeout`` on its own answers none of the questions a user actually has
    ("did it hang? is my key wrong? did it retry?"). These strings name the
    window that expired and point at the fix.
    """
    if isinstance(exc, httpx.ReadTimeout):
        seconds = getattr(provider, "read_timeout", 0) or 0
        return t("orch.err_read_timeout", seconds=f"{seconds:.0f}")
    if isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError)):
        return t("orch.err_connect")
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return t("orch.err_auth", status=status)
        if status == 429:
            return t("orch.err_rate_limited")
        if 500 <= status < 600:
            return t("orch.err_server", status=status)
        # 4xx other than auth/rate-limit: the status code is the whole message,
        # and it is identical in both languages by design.
        return f"HTTP {status}"
    if isinstance(exc, httpx.TransportError):
        return t("orch.err_transport", kind=type(exc).__name__)
    return type(exc).__name__


UNIT_CONCURRENCY_ENV = "CODEERRATUM_UNIT_CONCURRENCY"
DEFAULT_UNIT_CONCURRENCY = 4


# Crash checkpoint tuning. A unit is 60-120 s of paid generation, so writing the
# ledger after every single unit would reserialise the whole collection far more
# often than the state actually changes, while writing only at the end throws all
# of it away when the process dies. Either bound fires first.
CHECKPOINT_UNITS = 3
CHECKPOINT_INTERVAL_S = 45.0


def _checkpoint_gate() -> tuple[int, float]:
    """Read the checkpoint thresholds, tolerating a bad environment override."""
    units, interval = CHECKPOINT_UNITS, CHECKPOINT_INTERVAL_S
    raw_units = os.environ.get("CODEERRATUM_CHECKPOINT_UNITS", "").strip()
    if raw_units.isdigit() and int(raw_units) > 0:
        units = int(raw_units)
    raw_interval = os.environ.get("CODEERRATUM_CHECKPOINT_SECONDS", "").strip()
    try:
        value = float(raw_interval)
    except ValueError:
        value = 0.0
    if value > 0:
        interval = value
    return units, interval


def unit_concurrency() -> int:
    """How many model calls may be in flight at once, per model.

    One review unit is 60–120 s of generation and the calls are pure I/O wait, so
    running them one after another turned a 44-unit review into an hour of wall
    time for exactly the same tokens. The ceiling is not about local CPU: it is
    there to stay under a provider's rate limit. Override with
    ``CODEERRATUM_UNIT_CONCURRENCY`` (set 1 for a strictly serial run).
    """
    raw = os.environ.get(UNIT_CONCURRENCY_ENV, "").strip()
    if not raw:
        return DEFAULT_UNIT_CONCURRENCY
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_UNIT_CONCURRENCY
    return value if value > 0 else DEFAULT_UNIT_CONCURRENCY


def _make_provider(spec: ModelSpec) -> OpenAICompatProvider:
    provider = OpenAICompatProvider(spec.base_url, spec.api_key)
    provider.max_output_tokens = spec.max_tokens
    # family is set per-instance so two OpenAI-compatible endpoints from different
    # vendors are still recognized as heterogeneous by the registry (not by provider).
    provider.family = spec.resolved_family()
    return provider


def _context_for(
    unit: ReviewUnit, repo_root: Path, sources: dict[str, str] | None = None
) -> tuple[str, str]:
    ctx = build_context(unit, repo_root, sources)
    diags = collect_static(unit.primary_file, repo_root)
    callers = ctx.get("callers") or []
    context = "\n\n".join(
        part
        for part in [
            ctx.get("enclosing", ""),
            render_callers(callers, ctx.get("caller_snippets")) if callers else "",
        ]
        if part
    )
    return context, known_facts_block(diags)


def _expanded_context_for(
    finding: Finding,
    unit: ReviewUnit,
    repo_root: Path,
    sources: dict[str, str] | None = None,
) -> str:
    """Larger context for a falsifier retry after ``insufficient_context``.

    The review prompt shows the enclosing symbol and its callers only, so a
    claim about a helper, a sibling function, or a non-Python file (where no
    enclosing symbol is parsed at all) makes the falsifier abstain. This adds
    the anchor's own window when there is no enclosing symbol, plus the
    definitions of the symbols the claim names or the enclosing code calls.
    """
    ctx = build_context(unit, repo_root, sources)
    parts: list[str] = []
    enclosing = ctx.get("enclosing") or ""
    anchor = finding.anchors[0] if finding.anchors else None
    if enclosing:
        parts.append(enclosing)
    elif anchor is not None:
        window = anchor_window(unit, anchor.start_line, anchor.end_line, repo_root, sources)
        if window:
            parts.append(window)
    callers = ctx.get("callers") or []
    if callers:
        parts.append(render_callers(callers, ctx.get("caller_snippets")))
    code_text = enclosing or (anchor.snippet if anchor is not None else "")
    names = lookup_names(f"{finding.claim}\n{finding.detail or ''}", code_text)
    definitions = related_definitions_block(names, repo_root, sources)
    if definitions:
        parts.append("相关符号定义（仓库内按名检索）：\n" + definitions)
    return "\n\n".join(part for part in parts if part)


async def _review_with(
    provider: Provider,
    spec: ModelSpec,
    units: list[ReviewUnit],
    repo_root: Path,
    run_id: str,
    house_rules: str = "",
    sources: dict[str, str] | None = None,
    progress: Callable[[str], None] | None = None,
    on_findings: Callable[[ReviewUnit, list[Finding], str], None] | None = None,
    output_lang: str = "",
    sink: _PartialRun | None = None,
    on_unit_complete: Callable[[], None] | None = None,
    cache: UnitCache | None = None,
    context_depth: str = "off",
) -> tuple[dict[str, list[Finding]], list[dict], list[dict], list[dict]]:
    """Run one model over all units, a bounded number at a time.

    Returns its findings + rejected + call stats + diags. Completion order is not
    unit order once the gate is wider than one, so the "done" counter is a
    progress count rather than an index.

    ``on_findings`` is called per unit, as soon as that unit's findings are
    parsed — the UI streams them while the run is still going instead of staring
    at "unit 12/53" for minutes. It is presentation, so a listener that throws
    is swallowed: a broken log must never abandon a run someone is paying for.

    ``on_unit_complete`` is the crash checkpoint. It is a notification only — the
    caller reads the sink, which is why the mirror above must happen first. Like
    ``on_findings`` it is swallowed: a full disk must not abandon a paid run.
    """
    say = progress or (lambda _msg: None)
    per_unit: dict[str, list[Finding]] = {}
    rejected: list[dict] = []
    calls: list[dict] = []
    diags_all: list[dict] = []
    total = len(units)
    gate = asyncio.Semaphore(unit_concurrency())
    finished = 0
    counter = asyncio.Lock()
    aborted = asyncio.Event()

    async def one(idx: int, unit: ReviewUnit) -> None:
        nonlocal finished
        try:
            async with gate:
                # A sibling may have observed the stop while this task was
                # waiting for the gate. Without this check the semaphore hands
                # the slot to the next unit and it starts a brand-new paid call
                # after the user asked to stop.
                if aborted.is_set():
                    return
                say(
                    t(
                        "orch.unit_start",
                        model=spec.model_id,
                        idx=idx,
                        total=total,
                        file=unit.primary_file,
                    )
                )
                try:
                    findings, rej, completion, diags = await review_unit(
                        provider,
                        spec.model_id,
                        unit,
                        repo_root,
                        run_id,
                        house_rules,
                        sources,
                        output_lang=output_lang,
                        cache=cache,
                        max_tokens=spec.max_tokens,
                        context_depth=context_depth,
                    )
                except Exception as exc:  # noqa: BLE001 - one model/unit failing must not kill the run
                    rejected.append(
                        {
                            "unit_id": unit.unit_id,
                            "model": spec.model_id,
                            "reason": "provider_error",
                            "error": str(exc),
                            # Readable version for the report/notes; `error` keeps the
                            # raw exception text for whoever debugs the endpoint.
                            "error_hint": _failure_text(exc, provider),
                        }
                    )
                    # Mirror the drop too. Without it a run stopped after some
                    # units failed reported zero failures in its partial ledger,
                    # so `dropped_by_reason` and the run list under-counted the
                    # exact units the next resume is about to re-pay for.
                    if sink is not None:
                        sink.rejected.append(rejected[-1])
                        _notify(on_unit_complete)
                    say(
                        t(
                            "orch.unit_failed",
                            model=spec.model_id,
                            idx=idx,
                            total=total,
                            error=_failure_text(exc, provider),
                        )
                    )
                    return
                per_unit.setdefault(unit.unit_id, []).extend(findings)
                if sink is not None:
                    sink.per_unit.setdefault(spec.model_id, {}).setdefault(unit.unit_id, []).extend(
                        findings
                    )
                if on_findings and findings:
                    try:
                        on_findings(unit, findings, spec.model_id)
                    except Exception as exc:  # noqa: BLE001 - presentation cannot fail the run
                        # Swallowed so a broken listener cannot abandon a paid run —
                        # but not silently: a mis-wired callback looks exactly like
                        # "the UI shows nothing", which is the bug it exists to fix.
                        print(
                            f"[orchestrator] on_findings failed: {type(exc).__name__}: {exc}",
                            file=sys.stderr,
                        )
                for r in rej:
                    r = dict(r)
                    r["model"] = spec.model_id
                    rejected.append(r)
                    if sink is not None:
                        sink.rejected.append(r)
                diags_all.extend(diags)
                if sink is not None:
                    sink.diags.extend(diags)
                call = {
                    "model": spec.model_id,
                    "family": spec.resolved_family(),
                    "unit_id": unit.unit_id,
                    "latency_ms": completion.latency_ms,
                    "usage": completion.usage.model_dump(),
                    "raw_request_hash": completion.raw_request_hash,
                    # A reused unit is recorded like any other so the resume ledger
                    # still counts it as covered; the flag is what keeps the token
                    # and latency totals honest about it.
                    "cached": completion.cached,
                }
                calls.append(call)
                if sink is not None:
                    # Recorded before the stop check below: a unit that finished is
                    # part of the partial report even when its "done" log line is
                    # what observes the stop request.
                    sink.calls.append(call)
                    sink.units_done.add(unit.unit_id)
                # The ledger mirror above is what a checkpoint reads, so this fires
                # after it. With no sink there is nothing durable to flush.
                if sink is not None:
                    _notify(on_unit_complete)
                async with counter:
                    finished += 1
                    done = finished
                say(
                    t(
                        "orch.unit_done",
                        model=spec.model_id,
                        idx=done,
                        total=total,
                        n=len(findings),
                    )
                )
        except BaseException:
            aborted.set()
            raise

    tasks = [asyncio.create_task(one(idx, unit)) for idx, unit in enumerate(units, 1)]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        # A stop (or one unit's failure) must not leave sibling unit calls
        # running in the background. Plain gather propagates the first error but
        # keeps the other tasks alive, so they still spend tokens after the user
        # asked to stop.
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return per_unit, rejected, calls, diags_all


def _merge_verification(
    merged: list[Finding], verified: list[Finding], scanner_id: str, verifier_id: str
) -> tuple[list[Finding], int]:
    """Fold a strong model's re-review of hit units back into scanner findings.

    A finding both models reported gains a second ``assert`` verdict (and the
    ``unanimous`` label); a new finding only the verifier found is appended as
    ``unique``. Verdict roles — not a vote count — drive agreement, so a
    ``confirm`` here would be wrong: the verifier did review the code itself.
    """
    extra: list[Finding] = []
    for vf in verified:
        match = next((f for f in merged if same_issue(vf, f)), None)
        if match is not None:
            for mid in (scanner_id, verifier_id):
                if not any(v.model_id == mid and v.role == "assert" for v in match.verdicts):
                    match.verdicts.append(Verdict(model_id=mid, role="assert", reason=match.claim))
            if verifier_id not in match.source_models:
                match.source_models.append(verifier_id)
            match.agreement = agreement(match.verdicts)
            continue
        vf.verdicts.append(Verdict(model_id=verifier_id, role="assert", reason=vf.claim))
        vf.source_models = [verifier_id]
        vf.agreement = "unique"
        extra.append(vf)
    merged.extend(extra)
    return merged, len(extra)


def _flatten(per_unit: dict[str, list[Finding]], model_id: str) -> list[Finding]:
    out: list[Finding] = []
    for findings in per_unit.values():
        for f in findings:
            if not f.source_models:
                f.source_models = [model_id]
            out.append(f)
    return out


def _partial_collection(
    *,
    partial: _PartialRun,
    mode: str,
    reviewers: list[ModelSpec],
    falsifier_spec: ModelSpec | None,
    units: list[ReviewUnit],
    run_id: str,
    repo_root: Path,
    stage: str,
    rejected_category_counts: dict[str, int] | None,
    all_providers: list,
    budget_info: dict | None = None,
) -> tuple[FindingCollection, list[dict], list[dict]]:
    """Build the report payload from units that finished before a stop.

    Clustering still runs (cheap, deterministic) so duplicate claims from two
    reviewers collapse. Falsification does not: it is a paid model call and the
    user asked to stop spending. Every consumer must treat ``stopped`` as
    "coverage is incomplete", not as a clean result.
    """
    per_model_flat = {
        model_id: _flatten(per_unit, model_id) for model_id, per_unit in partial.per_unit.items()
    }
    # Coverage is counted per model. In dual/committee a unit is only fully
    # reviewed when every reviewer finished it; taking a union of unit ids would
    # report 2/2 covered when model A did unit 1 and model B did unit 2.
    per_model_units = {m.model_id: set(partial.per_unit.get(m.model_id, {})) for m in reviewers}
    unit_sets = list(per_model_units.values())
    fully_done = set.intersection(*unit_sets) if unit_sets else set()
    any_done = set.union(*unit_sets) if unit_sets else set()
    unit_reviews_done = sum(len(done) for done in unit_sets)
    if mode == "quick":
        model_id = reviewers[0].model_id
        merged = per_model_flat.get(model_id, [])
        for f in merged:
            f.agreement = "unverified" if not f.verdicts else "unique"
        comparison: dict = {}
    else:
        merged, raw_counts = cluster_findings(per_model_flat)
        comparison = {
            "mode": mode,
            "raw_counts": raw_counts,
            "after_clustering": len(merged),
            "after_falsification": None,
        }
    # Verdicts from verify calls that finished before the stop were paid for:
    # fold them in exactly as the normal path does, or the partial report
    # silently reverts those findings to the scanner-only state. The guard is the
    # data, not the mode string: tiered quick runs record mode="quick", so
    # comparing against "tiered" made this branch dead code and discarded a
    # verification round the user had already bought.
    if partial.verified:
        merged, _ = _merge_verification(
            merged, partial.verified, partial.verify_scanner, partial.verify_verifier
        )
    merged = rank_findings(merged, rejected_category_counts)
    comparison["parse"], comparison["parse_failures"] = _parse_snapshot(all_providers)
    comparison["stopped"] = {
        "stage": stage,
        "units_completed": len(fully_done),
        "units_partial": len(any_done - fully_done),
        "units_total": len(units),
        "unit_reviews_completed": unit_reviews_done,
        "unit_reviews_total": len(units) * len(reviewers),
        "calls": len(partial.calls),
    }
    if budget_info:
        # "stopped" says where it stopped; "budget" says the stop was not the user's choice.
        comparison["budget"] = budget_info
    return (
        FindingCollection(
            run_id=run_id,
            repo=str(repo_root),
            commit="",
            model_id=",".join(m.model_id for m in reviewers),
            spec_level="L1",
            mode=mode,
            reviewer_models=[m.model_id for m in reviewers],
            falsifier_model=falsifier_spec.model_id if falsifier_spec else None,
            falsification_note=(
                "verify-round (tiered): no falsification round in quick mode"
                if getattr(partial, "verify_verifier", None)
                else "skipped: single-model quick mode has no falsification round"
                if mode == "quick"
                else ""
            ),
            comparison=comparison,
            findings=merged,
            rejected=partial.rejected,
            stopped=True,
        ),
        partial.calls,
        partial.diags,
    )


async def run_review(
    registry: ModelRegistry,
    mode: str,
    units: list[ReviewUnit],
    repo_root: Path,
    run_id: str,
    author_model: str | None = None,
    rejected_category_counts: dict[str, int] | None = None,
    house_rules: str = "",
    sources: dict[str, str] | None = None,
    progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    pinned: list[str] | None = None,
    on_findings: Callable[[ReviewUnit, list[Finding], str], None] | None = None,
    output_lang: str = "",
    tiered: bool = False,
    on_checkpoint: Callable[[FindingCollection, list, list], None] | None = None,
    unit_cache: UnitCache | None = None,
    token_budget: int | None = None,
    falsify_scope: str = DEFAULT_FALSIFY_SCOPE,
    context_depth: str = "off",
) -> tuple[FindingCollection, list[dict], list[dict]]:
    """Orchestrate a full run. Returns (collection, call stats, all static diags).

    ``token_budget`` is a whole-run fuse, counted in input+output tokens across
    every model call: crossing it stops the run the same way a user stop does
    (partial report, resumable). Replayed unit-cache calls carry zero usage, so
    reuse does not burn the budget.

    Works for quick (1 model) as well as dual/committee (N pinned model versions).
    In dual/committee, findings are clustered and merged across models, then a
    model that did not assert a finding tries to falsify each high-value one.

    ``on_checkpoint`` turns the run artifacts into a live ledger. Without it the
    only durable copy of a 200-unit run is written after the last unit returns,
    so a process killed at 95% loses 95% of the tokens; with it the caller can
    persist the same partial shape a stop would produce, every few units. It is
    called on the event loop with a collection, the call ledger and the static
    diags, and must not raise (the pipeline's writer is wrapped anyway).

    ``house_rules`` only reaches the reviewers. The falsifier is deliberately left
    with the stock prompt: a falsifier that has absorbed the project's conventions
    would start agreeing with the reviewer for the wrong reason, which destroys the
    independence the falsification round exists to provide. ``output_lang`` does
    reach the falsifier — it is presentation, not content, and a verdict in a
    language the reader cannot read is worse than no verdict.
    """
    say = progress or (lambda _msg: None)
    context_depth = normalize_context_depth(context_depth)
    active: set[asyncio.Task] = set()
    # Every provider owns a pooled HTTP client. Track them all here so the
    # finally block releases sockets even when a unit or the whole run fails.
    all_providers: list = []
    partial = _PartialRun()
    # Which paid phase a stop landed in. Reported so "stopped during falsify"
    # does not read like "stopped with the review half done".
    stage = "routing"
    falsifier_spec: ModelSpec | None = None
    # A budget breach is a stop the *machine* requested: same partial path,
    # different reason in the report. The flag survives into the except handler
    # so a user stop and a budget stop are never conflated.
    budget_hit = False

    def _spent_tokens() -> int:
        total = 0
        for c in partial.calls:
            usage = c.get("usage") or {}
            total += int(usage.get("input_tokens", 0) or 0) + int(
                usage.get("output_tokens", 0) or 0
            )
        return total

    # ---- crash checkpoint -------------------------------------------------
    # The partial-collection builder is the same one a stop uses, so a crash and
    # a stop leave the ledger in one shape rather than two. Cluster/rank work is
    # milliseconds against the 60-120 s of generation it is protecting, but it
    # still runs on the event loop, hence the throttle.
    ckpt_units, ckpt_seconds = _checkpoint_gate()
    ckpt = {"since": 0, "at": time.monotonic()}

    def _flush_checkpoint(force: bool = False) -> None:
        if on_checkpoint is None or not partial.units_done:
            return
        now = time.monotonic()
        if not force and (ckpt["since"] < ckpt_units and now - ckpt["at"] < ckpt_seconds):
            return
        ckpt["since"] = 0
        ckpt["at"] = now
        try:
            payload = _partial_collection(
                partial=partial,
                mode=mode,
                reviewers=reviewers,
                falsifier_spec=falsifier_spec,
                units=units,
                run_id=run_id,
                repo_root=repo_root,
                stage=stage,
                rejected_category_counts=rejected_category_counts,
                all_providers=all_providers,
            )
        except Exception as exc:  # noqa: BLE001 - a failed checkpoint must not kill a paid run
            print(
                f"[orchestrator] checkpoint build failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return
        try:
            on_checkpoint(*payload)
        except Exception as exc:  # noqa: BLE001 - same contract
            print(
                f"[orchestrator] checkpoint write failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    def _note_unit_done() -> None:
        ckpt["since"] += 1
        _flush_checkpoint()

    async def watch_stop() -> None:
        """Cancel every in-flight call when the user stops or the budget burns out."""
        nonlocal budget_hit
        while True:
            if token_budget and _spent_tokens() >= token_budget:
                budget_hit = True
                say(t("orch.budget_stop", spent=_spent_tokens(), budget=token_budget))
            if (should_stop and should_stop()) or budget_hit:
                for task in list(active):
                    if not task.done():
                        task.cancel()
                return
            await asyncio.sleep(0.15)

    watcher = asyncio.create_task(watch_stop())
    try:
        scanner_spec: ModelSpec | None = None
        verifier_spec: ModelSpec | None = None
        if mode == "quick" and tiered:
            scanner_spec, verifier_spec = registry.route_quick_tier(
                pinned=pinned, author_model=author_model
            )
            reviewers = [scanner_spec]
            falsifier_spec = None
            if verifier_spec is not None:
                say(
                    t(
                        "orch.tier_start",
                        scanner=scanner_spec.model_id,
                        verifier=verifier_spec.model_id,
                    )
                )
        else:
            reviewers, falsifier_spec = registry.route(
                mode,
                author_model=author_model,
                pinned=pinned,  # type: ignore[arg-type]
            )
        say(t("orch.start", models=len(reviewers), units=len(units)))
        stage = "review"

        providers = {m.model_id: _make_provider(m) for m in reviewers}
        all_providers.extend(providers.values())
        review_tasks = [
            asyncio.create_task(
                _review_with(
                    providers[m.model_id],
                    m,
                    units,
                    repo_root,
                    run_id,
                    house_rules,
                    sources,
                    progress=say,
                    on_findings=on_findings,
                    output_lang=output_lang,
                    sink=partial,
                    on_unit_complete=_note_unit_done,
                    cache=unit_cache,
                    context_depth=context_depth,
                )
            )
            for m in reviewers
        ]
        active.update(review_tasks)
        results = await asyncio.gather(*review_tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise ReviewCancelled(t("server.stopped_by_user")) from result
                raise result
        # The review phase is paid and complete: make it durable before
        # falsification/verification spends anything more. If the process dies in
        # that later window, resume finds every review call in the ledger and
        # reports "nothing left" instead of re-billing the whole run.
        _flush_checkpoint(force=True)
        say(t("orch.merged"))
        stage = "cluster"

        per_model_reviews: dict[str, dict[str, list[Finding]]] = {}
        all_rejected: list[dict] = []
        all_calls: list[dict] = []
        all_diags: list[dict] = []
        for m, (per_unit, rej, calls, diags) in zip(reviewers, results, strict=True):
            per_model_reviews[m.model_id] = per_unit
            all_rejected.extend(rej)
            all_calls.extend(calls)
            all_diags.extend(diags)

        if mode == "quick":
            scanner_id = reviewers[0].model_id
            merged = _flatten(per_model_reviews[scanner_id], scanner_id)
            for f in merged:
                f.agreement = "unverified" if not f.verdicts else "unique"

            comparison: dict = {}
            if verifier_spec is not None and merged:
                # Re-review only the units that actually produced a finding. A
                # clean sweep costs no second call; a hit costs one call per unit
                # instead of one per finding, which is the whole time saving.
                hit_units = {f.unit_id for f in merged}
                verify_units = [u for u in units if u.unit_id in hit_units]
                if verify_units:
                    stage = "verify"
                    say(
                        t(
                            "orch.verify_round",
                            n=len(verify_units),
                            verifier=verifier_spec.model_id,
                        )
                    )
                    verify_provider = _make_provider(verifier_spec)
                    all_providers.append(verify_provider)
                    partial.verify_scanner = scanner_id
                    partial.verify_verifier = verifier_spec.model_id
                    verify_gate = asyncio.Semaphore(unit_concurrency())

                    async def verify_one(unit: ReviewUnit):
                        if should_stop and should_stop():
                            raise ReviewCancelled(t("server.stopped_by_user"))
                        async with verify_gate:
                            task = asyncio.create_task(
                                review_unit(
                                    verify_provider,
                                    verifier_spec.model_id,  # type: ignore[union-attr]
                                    unit,
                                    repo_root,
                                    run_id,
                                    house_rules,
                                    sources,
                                    output_lang,
                                    unit_cache,
                                    max_tokens=verifier_spec.max_tokens,  # type: ignore[union-attr]
                                    context_depth=context_depth,
                                )
                            )
                            active.add(task)
                            return await task

                    # Same sibling-recovery contract as falsify: a stop while
                    # some verifiers are still queued on the gate must cancel
                    # them too, not leave paid calls running in the background.
                    verify_tasks = [asyncio.create_task(verify_one(u)) for u in verify_units]
                    try:
                        vresults = await asyncio.gather(*verify_tasks, return_exceptions=True)
                    except BaseException:
                        for task in verify_tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*verify_tasks, return_exceptions=True)
                        raise
                    verified: list[Finding] = []
                    cancelled: asyncio.CancelledError | None = None
                    for unit, res in zip(verify_units, vresults, strict=True):
                        if isinstance(res, BaseException):
                            if isinstance(res, asyncio.CancelledError):
                                # Keep walking the remaining results: verdicts
                                # that already finished were paid for and must
                                # reach the partial report too. The raise below
                                # (after the loop) turns this into a partial
                                # collection via the outer handler.
                                cancelled = res
                                continue
                            error_call = {
                                "model": verifier_spec.model_id,
                                "role": "verify",
                                "unit_id": unit.unit_id,
                                "verdict": "error",
                                "error": str(res),
                            }
                            all_calls.append(error_call)
                            partial.calls.append(error_call)
                            say(
                                t(
                                    "orch.verify_failed",
                                    model=verifier_spec.model_id,
                                    file=unit.primary_file,
                                )
                            )
                            # A verifier that blew up must be visible in
                            # run_rejections like any other machine drop.
                            # Previously it only landed in calls.json
                            # (verdict=error), so `dropped_by_reason` and the
                            # report notes both under-counted.
                            rejection = {
                                "unit_id": unit.unit_id,
                                "model": verifier_spec.model_id,
                                "reason": "verify_error",
                                "error": str(res),
                                "error_hint": _failure_text(res, verify_provider),
                            }
                            all_rejected.append(rejection)
                            partial.rejected.append(rejection)
                            continue
                        vf, rej, completion, diags = res
                        all_rejected.extend(rej)
                        partial.rejected.extend(rej)
                        all_diags.extend(diags)
                        partial.diags.extend(diags)
                        call = {
                            "model": verifier_spec.model_id,
                            "family": verify_provider.family,
                            "unit_id": unit.unit_id,
                            "role": "verify",
                            "latency_ms": completion.latency_ms,
                            "usage": completion.usage.model_dump(),
                            # Same reason as the review rows: a replayed verification
                            # costs 0 tokens, and calls.json has to say why.
                            "cached": completion.cached,
                        }
                        all_calls.append(call)
                        partial.calls.append(call)
                        verified.extend(vf)
                        partial.verified.extend(vf)
                    if cancelled is not None:
                        raise ReviewCancelled(t("server.stopped_by_user")) from cancelled
                    merged, extra = _merge_verification(
                        merged, verified, scanner_id, verifier_spec.model_id
                    )
                    comparison = {
                        "mode": "tiered",
                        "scanner": scanner_id,
                        "verifier": verifier_spec.model_id,
                        # Attempted units, not successful ones: failed verifier
                        # calls are counted in verify_failed_units so the cross
                        # review stats cannot look more complete than it was.
                        "verified_units": len(verify_units),
                        "verify_failed_units": sum(
                            1
                            for res in vresults
                            if isinstance(res, BaseException)
                            and not isinstance(res, asyncio.CancelledError)
                        ),
                        "verify_only_findings": extra,
                    }
            merged = rank_findings(merged, rejected_category_counts)
            # Quick returns before the multi-model comparison block below, so
            # roll parse health up here too. Otherwise the default mode writes
            # an empty parse_stats.json even when the parser lost findings.
            comparison["parse"], comparison["parse_failures"] = _parse_snapshot(all_providers)
            return (
                FindingCollection(
                    run_id=run_id,
                    repo=str(repo_root),
                    commit="",
                    model_id=scanner_id,
                    spec_level="L1",
                    mode="quick",
                    reviewer_models=[scanner_id],
                    falsification_note=(
                        # Tiered quick runs a second-model verify round, which is
                        # re-review, not falsification; keep the two labels apart
                        # so the report cannot imply a falsify round happened.
                        "verify-round (tiered): no falsification round in quick mode"
                        if verifier_spec is not None
                        else "skipped: single-model quick mode has no falsification round"
                    ),
                    comparison=comparison,
                    findings=merged,
                    rejected=all_rejected,
                ),
                all_calls,
                all_diags,
            )

        # Multi-model: cluster + merge across models.
        per_model_flat = {
            mid: _flatten(per_unit, mid) for mid, per_unit in per_model_reviews.items()
        }
        merged, raw_counts = cluster_findings(per_model_flat)

        # Falsification: a spare model if available, else cross-falsify between reviewers.
        if falsifier_spec is not None:
            falsifier_provider = _make_provider(falsifier_spec)
            all_providers.append(falsifier_provider)
        else:
            falsifier_provider = None

        units_by_id = {u.unit_id: u for u in units}
        stage = "falsify"
        targets = [f for f in merged if should_falsify(f, falsify_scope)]
        if targets:
            say(t("orch.falsify_round", n=len(targets)))
        # Falsification is another full model call per finding. Sequentially that
        # was another 20–40 minutes on a big run, for calls that only wait on the
        # network — so it runs through the same gate as the review loop.
        falsify_gate = asyncio.Semaphore(unit_concurrency())

        async def falsify_one(f: Finding) -> None:
            if should_stop and should_stop():
                raise ReviewCancelled(t("server.stopped_by_user"))
            source_models = set(f.source_models)
            source_unit = units_by_id.get(f.unit_id)
            # build_context runs a whole-project reference search and
            # collect_static runs ruff+mypy subprocesses (each up to 120 s). On
            # the event loop that froze every in-flight HTTP response and the
            # stop watcher for the whole duration; the review phase already
            # offloads the same two calls with to_thread.
            context, facts = (
                await asyncio.to_thread(_context_for, source_unit, repo_root, sources)
                if source_unit
                else ("", "")
            )
            # Pick a falsifier that did not assert the finding; prefer the dedicated
            # spare model, otherwise a reviewer outside the finding's source models.
            chosen_provider: Provider | None = None
            chosen_model = ""
            if falsifier_spec is not None and falsifier_spec.model_id not in source_models:
                chosen_provider = falsifier_provider
                chosen_model = falsifier_spec.model_id
            else:
                for m in reviewers:
                    if m.model_id not in source_models:
                        chosen_provider = providers[m.model_id]
                        chosen_model = m.model_id
                        break
            if chosen_provider is None:
                return  # every reviewer reported it and no spare model — leave agreement as-is
            retry_state = {"used": False}

            async def _expand() -> str:
                # Only paid when the falsifier answers insufficient_context, and
                # off the event loop: build_context runs a project-wide search.
                retry_state["used"] = True
                if source_unit is None:
                    return context
                return await asyncio.to_thread(
                    _expanded_context_for, f, source_unit, repo_root, sources
                )

            async with falsify_gate:
                try:
                    falsify_task = asyncio.create_task(
                        falsify_finding(
                            chosen_provider,
                            chosen_model,
                            f,
                            context,
                            facts,
                            output_lang,
                            expand_context=_expand,
                        )
                    )
                    active.add(falsify_task)
                    verdict, completion = await falsify_task
                    call = {
                        "model": chosen_model,
                        "family": chosen_provider.family,
                        "unit_id": f.unit_id,
                        "role": "falsify",
                        "verdict": verdict.verdict,
                        "latency_ms": completion.latency_ms,
                        "usage": completion.usage.model_dump(),
                    }
                    if retry_state["used"]:
                        call["falsify_retry"] = True
                    all_calls.append(call)
                    # Mirror into the partial sink so a stop landing in this
                    # phase still reports the calls (and tokens) it consumed.
                    partial.calls.append(call)
                    say(
                        t(
                            "orch.falsify_verdict",
                            model=chosen_model,
                            verdict=verdict.verdict,
                            claim=_one_line(f.claim),
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    error_call = {
                        "model": chosen_model,
                        "role": "falsify",
                        "verdict": "error",
                        "error": str(exc),
                    }
                    all_calls.append(error_call)
                    partial.calls.append(error_call)
                    say(
                        t(
                            "orch.falsify_failed",
                            model=chosen_model,
                            claim=_one_line(f.claim),
                        )
                    )

        if targets:
            # Same sibling-recovery contract as the review gather below: a
            # propagated cancellation (or one falsify_one crashing) must not
            # leave the remaining paid calls running in the background.
            falsify_tasks = [asyncio.create_task(falsify_one(f)) for f in targets]
            try:
                await asyncio.gather(*falsify_tasks)
            except BaseException:
                for task in falsify_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*falsify_tasks, return_exceptions=True)
                raise

        # Recompute agreement after falsification and drop fully-refuted findings that
        # were only ever asserted by a single model (a unique claim that got broken).
        from .aggregator import agreement as calc_agreement

        surviving: list[Finding] = []
        refuted_findings: list[Finding] = []
        for f in merged:
            f.agreement = calc_agreement(f.verdicts)
            refutes = [v for v in f.verdicts if v.role == "refute"]
            asserts = [v for v in f.verdicts if v.role in ("assert", "confirm")]
            if (
                len(sources_of(f)) <= 1
                and refutes
                and not any(v.role == "confirm" for v in f.verdicts)
            ):
                # single-source claim that the falsifier broke with a counterexample
                rejection = {
                    "unit_id": f.unit_id,
                    "model": ",".join(f.source_models),
                    "reason": "refuted",
                    "claim": f.claim,
                    "finding_id": f.id,
                    "source_models": list(f.source_models),
                    "verdicts": [v.model_dump(mode="json") for v in f.verdicts],
                }
                all_rejected.append(rejection)
                partial.rejected.append(rejection)
                # Keep the full finding for the profile writer: a broken unique
                # claim is exactly the sample that distinguishes a careful model
                # from one that only reports a lot. It must not enter `findings`,
                # whose status column is reserved for human adjudication.
                refuted_findings.append(f)
                continue
            if not asserts and not refutes:
                continue
            surviving.append(f)

        surviving = rank_findings(surviving, rejected_category_counts)

        comparison = {
            "mode": mode,
            "raw_counts": raw_counts,
            "after_clustering": len(merged),
            "after_falsification": len(surviving),
            "zones": {k: len(v) for k, v in _zone_split(surviving).items()},
        }
        # Parse health is a hard gate, so it must outlive the process. Without
        # these artifacts a run that quietly lost findings is indistinguishable
        # from one where the model genuinely found nothing.
        comparison["parse"], comparison["parse_failures"] = _parse_snapshot(all_providers)

        collection = FindingCollection(
            run_id=run_id,
            repo=str(repo_root),
            commit="",
            model_id=",".join(m.model_id for m in reviewers),
            spec_level="L1",
            mode=mode,
            reviewer_models=[m.model_id for m in reviewers],
            falsifier_model=falsifier_spec.model_id if falsifier_spec else None,
            falsification_note=(
                # Only a structural skip is worth labelling; an empty target set
                # under an active scope just means nothing met the falsify bar.
                "skipped: falsify_scope=off" if not targets and falsify_scope == "off" else ""
            ),
            comparison=comparison,
            findings=surviving,
            refuted_findings=refuted_findings,
            rejected=all_rejected,
        )
        return collection, all_calls, all_diags
    except (ReviewCancelled, asyncio.CancelledError) as exc:
        stopped = (
            isinstance(exc, ReviewCancelled) or bool(should_stop and should_stop()) or budget_hit
        )
        if not stopped:
            raise
        if not partial.units_done:
            # The fuse wins over the stop narrative: a cancelled review task
            # surfaces as ReviewCancelled("stopped by user") from the gather, so
            # checking the exception type first would mislabel a budget stop as a
            # human decision and hide that the money ran out before unit one.
            if budget_hit:
                raise ReviewCancelled(
                    t("orch.budget_cancelled", spent=_spent_tokens(), budget=token_budget)
                ) from exc
            if isinstance(exc, ReviewCancelled):
                raise
            raise ReviewCancelled(t("server.stopped_by_user")) from exc
        return _partial_collection(
            partial=partial,
            mode=mode,
            reviewers=reviewers,
            falsifier_spec=falsifier_spec,
            units=units,
            run_id=run_id,
            repo_root=repo_root,
            stage=stage,
            rejected_category_counts=rejected_category_counts,
            all_providers=all_providers,
            budget_info=(
                {"token_budget": token_budget, "spent": _spent_tokens()} if budget_hit else None
            ),
        )
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        for provider in all_providers:
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()


def sources_of(f: Finding) -> list[str]:
    return f.source_models or [v.model_id for v in f.verdicts if v.role == "assert"]


def _zone_split(findings: list[Finding]) -> dict[str, list[Finding]]:
    zones: dict[str, list[Finding]] = {"consensus": [], "unique": [], "conflict": []}
    for f in findings:
        if f.agreement == "conflict":
            zones["conflict"].append(f)
        elif f.agreement in ("unanimous", "majority"):
            zones["consensus"].append(f)
        else:
            zones["unique"].append(f)
    return zones
