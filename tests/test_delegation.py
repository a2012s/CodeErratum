"""Delegation mode: prepare prompts without a provider, commit host-model findings.

Zero-config path for coding agents (Claude Code / Codex / Cursor): the host
already has a paid model, so CodeErratum must not demand a second API key.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from codeerratum import delegation
from codeerratum.cli import app
from codeerratum.models.finding import DefectCategory, Lens, Severity
from codeerratum.review.schema import LLMSuggestion


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "a.py").write_text("def foo():\n    x = 1\n    return x\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "a@b"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "a"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("def foo():\n    x = 2\n    return x\n", encoding="utf-8")
    return tmp_path


def _llm_review(file: str, start: int = 2) -> dict:
    return {
        "summary": "x changed from 1 to 2",
        "findings": [
            {
                "lens": "correctness",
                "category": "boundary",
                "severity": "P1",
                "claim": "x should stay 1",
                "detail": "Changing x to 2 breaks the caller",
                "anchor": {
                    "file": file,
                    "start_line": start,
                    "end_line": start,
                    "snippet": "    x = 2",
                },
                "suggestion": {
                    "diff": None,
                    "explanation": "Set x back to 1",
                    "acceptance": "pytest -q",
                },
            }
        ],
    }


def test_prepare_needs_no_provider_config(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path)
    # No config.json, no env vars: the whole point of delegation.
    for key in ("CODEERRATUM_BASE_URL", "CODEERRATUM_MODELS", "CODEERRATUM_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    assert prepared.units, "a changed unit should be prepared"
    assert prepared.run_dir.exists()
    assert json.loads((prepared.run_dir / "delegation.json").read_text())["units"]


def test_prepare_emits_system_and_user_messages(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    task = prepared.units[0]
    messages = task["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert "x = 2" in messages[1]["content"]
    assert task["unit_id"]
    assert task["schema"]["title"] == "LLMReview"


def test_commit_turns_host_findings_into_work_order(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    task = prepared.units[0]
    reviews = {task["unit_id"]: _llm_review(task["file"], task["anchor_hint"])}
    outcome = delegation.commit_review(repo, prepared.run_id, reviews)
    assert outcome.collection.findings
    assert "x should stay 1" in outcome.markdown
    assert (prepared.run_dir / "findings.json").exists()
    assert (prepared.run_dir / "calls.json").exists()


def test_commit_validates_anchor_snippet(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    task = prepared.units[0]
    review = _llm_review(task["file"], task["anchor_hint"])
    review["findings"][0]["anchor"]["snippet"] = "    x = 999"
    outcome = delegation.commit_review(repo, prepared.run_id, {task["unit_id"]: review})
    assert not outcome.collection.findings
    assert any(r.get("reason") == "anchor_mismatch" for r in outcome.collection.rejected)


def test_commit_rejects_unknown_unit(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    with pytest.raises(delegation.DelegationError, match="unknown unit"):
        delegation.commit_review(repo, prepared.run_id, {"not-a-unit": _llm_review("a.py")})


def test_cli_delegate_prepare_and_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["delegate-prepare", "--repo", str(repo), "--diff", "HEAD"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    run_id = payload["run_id"]
    task = payload["units"][0]
    reviews = {task["unit_id"]: _llm_review(task["file"], task["anchor_hint"])}
    reviews_path = tmp_path / "reviews.json"
    reviews_path.write_text(json.dumps(reviews), encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "delegate-commit",
            "--repo",
            str(repo),
            "--run-id",
            run_id,
            "--reviews",
            str(reviews_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Findings: 1" in result.output
    work_order = (repo / ".codeerratum" / "runs" / run_id / "review.md").read_text()
    assert "x should stay 1" in work_order


def test_mcp_exposes_delegation_tools() -> None:
    from codeerratum.mcp.server import TOOLS

    names = {t["name"] for t in TOOLS}
    assert "delegate_prepare" in names
    assert "delegate_commit" in names


def test_llm_review_schema_is_stable() -> None:
    # Guard the contract the host agent is told to fill in.
    from codeerratum.review.schema import LLMReview

    schema = LLMReview.model_json_schema()
    assert "findings" in schema["properties"]
    assert "summary" in schema["properties"]
    assert LLMSuggestion.model_fields["acceptance"].is_required()
    assert Lens("correctness") == Lens.CORRECTNESS
    assert DefectCategory("boundary") == DefectCategory.BOUNDARY
    assert "P1" in Severity.__args__  # type: ignore[attr-defined]


def test_relative_out_lands_in_the_reviewed_repo(tmp_path: Path, monkeypatch) -> None:
    """--repo exists because cwd is usually not the repo under review.

    The default --out is the relative "erratumReview.md". Resolving it against the
    caller's cwd writes the work order somewhere nobody looks — and, from a test
    run, into this project's own tracked erratumReview.md.
    """
    (tmp_path / "repo").mkdir()
    repo = _repo(tmp_path / "repo")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    prepared = delegation.prepare_review(repo, diff_spec="HEAD")
    task = prepared.units[0]
    delegation.commit_review(
        repo,
        prepared.run_id,
        {task["unit_id"]: _llm_review(task["file"], task["anchor_hint"])},
        out=Path("work-order.md"),
    )

    assert (repo / "work-order.md").exists()
    assert not (elsewhere / "work-order.md").exists()
