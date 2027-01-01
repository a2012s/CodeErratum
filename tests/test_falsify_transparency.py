"""Falsification transparency (0.8.7).

quick mode returns before clustering, so its falsify_scope is a no-op. These
tests pin the three surfaces that must say so instead of staying silent:
``FindingCollection.falsification_note``, the review.md header marker, and
``run_meta.json``'s ``falsification`` label.
"""

import asyncio
import json
import subprocess

from codeerratum import pipeline
from codeerratum.models import ModelSpec
from codeerratum.models.finding import (
    Anchor,
    DefectCategory,
    Finding,
    Lens,
    Suggestion,
    snippet_hash,
)
from codeerratum.models.unit import Hunk, ReviewUnit
from codeerratum.report import render_markdown
from codeerratum.review import orchestrator as orch


def _finding(index: int, model: str = "m") -> Finding:
    snippet = f"x{index} = 1\n"
    return Finding(
        id=f"{index:016d}",
        unit_id=f"u{index}",
        lens=Lens.CORRECTNESS,
        category=DefectCategory.BOUNDARY,
        severity="P2",
        claim=f"问题{index}",
        detail="d",
        anchors=[
            Anchor(
                file="a.py",
                start_line=index,
                end_line=index,
                snippet=snippet,
                snippet_hash=snippet_hash(snippet),
            )
        ],
        agreement="unique",
        source_models=[model],
        suggestion=Suggestion(diff=None, explanation="e", acceptance="pytest -q"),
    )


def _unit(index: int) -> ReviewUnit:
    return ReviewUnit(
        unit_id=f"u{index}",
        primary_file="a.py",
        symbol=f"f{index}",
        kind="function",
        hunks=[Hunk(old_start=1, old_lines=2, new_start=index, new_lines=2, content="+x")],
        changed_lines=1,
    )


def _fake_review_with(findings_by_model: dict[str, list[Finding]]):
    """A ``_review_with`` double: every unit reports the model's findings."""

    async def fake(
        provider,
        spec,
        units,
        repo_root,
        run_id,
        house_rules="",
        sources=None,
        progress=None,
        on_findings=None,
        output_lang="",
        sink=None,
        on_unit_complete=None,
        cache=None,
        context_depth="off",
    ):
        assert sink is not None
        per_unit: dict = {}
        wanted = findings_by_model.get(spec.model_id, [])
        for _index, unit in enumerate(units, start=1):
            matched = [f for f in wanted if f.unit_id == unit.unit_id]
            per_unit[unit.unit_id] = matched
            sink.per_unit.setdefault(spec.model_id, {})[unit.unit_id] = matched
            sink.calls.append({"model": spec.model_id, "unit_id": unit.unit_id, "usage": {}})
            sink.units_done.add(unit.unit_id)
            if on_unit_complete:
                on_unit_complete()
        return per_unit, [], list(sink.calls), []

    return fake


class _QuickRegistry:
    def route(self, mode, author_model=None, pinned=None):
        return [ModelSpec(model_id="m", base_url="http://x")], None

    def route_quick_tier(self, pinned=None, author_model=None):
        return (
            ModelSpec(model_id="m", base_url="http://x"),
            ModelSpec(model_id="v", base_url="http://x"),
        )


class _DualRegistry:
    def route(self, mode, author_model=None, pinned=None):
        return (
            [
                ModelSpec(model_id="a", base_url="http://x"),
                ModelSpec(model_id="b", base_url="http://x"),
            ],
            None,
        )


def _run(registry, mode, tmp_path, monkeypatch, findings, falsify_scope="high_risk", tiered=False):
    monkeypatch.setattr(orch, "_make_provider", lambda _spec: object())
    monkeypatch.setattr(orch, "_review_with", _fake_review_with(findings))
    collection, calls, _diags = asyncio.run(
        orch.run_review(
            registry,
            mode,
            [_unit(1), _unit(2)],
            tmp_path,
            "run",
            falsify_scope=falsify_scope,
            tiered=tiered,
        )
    )
    return collection, calls


def test_quick_run_labels_the_missing_falsification(tmp_path, monkeypatch):
    collection, _calls = _run(
        _QuickRegistry(), "quick", tmp_path, monkeypatch, {"m": [_finding(1)]}
    )
    assert collection.mode == "quick"
    assert collection.falsifier_model is None
    assert "single-model quick" in collection.falsification_note
    markdown = render_markdown(collection, "ts")
    assert "证伪=未运行" in markdown
    assert "证伪=m" not in markdown


def test_tiered_quick_note_names_the_verify_round(tmp_path, monkeypatch):
    collection, calls = _run(
        _QuickRegistry(), "quick", tmp_path, monkeypatch, {"m": [_finding(1)]}, tiered=True
    )
    # The verifier seat is an ``object()`` provider, so its verify call fails and
    # is recorded; the structural label must still name a verify round, not a
    # falsify round.
    assert "verify-round" in collection.falsification_note
    assert any(call.get("role") == "verify" for call in calls)


def test_dual_run_does_not_claim_a_missing_falsification(tmp_path, monkeypatch):
    # The P2 boundary finding does not meet the high_risk falsify bar, so
    # targets are empty while the scope is active: nothing ran, but that is a
    # target-set fact, not a structural skip — it must stay unlabelled.
    collection, _calls = _run(
        _DualRegistry(), "dual", tmp_path, monkeypatch, {"a": [_finding(1, "a")]}
    )
    assert collection.mode == "dual"
    assert collection.falsifier_model is None
    assert collection.falsification_note == ""
    markdown = render_markdown(collection, "ts")
    assert "证伪=未运行" not in markdown


def test_dual_with_scope_off_records_the_structural_skip(tmp_path, monkeypatch):
    collection, _calls = _run(
        _DualRegistry(),
        "dual",
        tmp_path,
        monkeypatch,
        {"a": [_finding(1, "a")]},
        falsify_scope="off",
    )
    assert "falsify_scope=off" in collection.falsification_note
    assert "证伪=未运行" in render_markdown(collection, "ts")


def test_falsification_label_covers_every_shape():
    assert pipeline._falsification_label("quick", True) == "verify-round (tiered)"
    assert pipeline._falsification_label("quick", False) == "skipped (single-model quick)"
    assert pipeline._falsification_label("dual", False) == "falsify-round"
    assert pipeline._falsification_label("committee", False) == "falsify-round"


def test_run_meta_and_notice_tell_the_quick_truth(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "t@t"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True)
    (repo / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "one"], cwd=repo, check=True)

    monkeypatch.setenv("CODEERRATUM_BASE_URL", "http://x")
    monkeypatch.setenv("CODEERRATUM_MODEL", "m")
    monkeypatch.delenv("CODEERRATUM_MODELS", raising=False)

    async def fake_run(*_args, **_kwargs):
        return (
            pipeline.FindingCollection(
                run_id=_kwargs.get("run_id", "r"),
                repo=str(repo),
                commit="",
                model_id="m",
                spec_level="L1",
            ),
            [],
            [],
        )

    monkeypatch.setattr(pipeline, "run_review", fake_run)
    messages: list[str] = []
    outcome = pipeline.execute_review(
        repo, diff_spec="HEAD", falsify_scope="high_risk", progress=messages.append
    )

    run_meta = json.loads((outcome.run_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert run_meta["mode"] == "quick"
    assert run_meta["falsification"] == "skipped (single-model quick)"
    # The scope was requested but cannot run here — the run must say so live.
    assert any("falsify_scope=high_risk" in m for m in messages)
