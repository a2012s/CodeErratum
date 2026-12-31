"""triage listing and prefix-safe accept / reject."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from codeerratum.cli import app
from codeerratum.models import Anchor, Finding, FindingCollection, Suggestion
from codeerratum.models.finding import DefectCategory, Lens, snippet_hash
from codeerratum.store import ReviewStore

runner = CliRunner()


def _finding(fid: str, severity: str, claim: str, file: str = "a.py", line: int = 1) -> Finding:
    snippet = "x = 1\n"
    return Finding(
        id=fid,
        unit_id="u",
        lens=Lens.CORRECTNESS,
        category=DefectCategory.BOUNDARY,
        severity=severity,
        claim=claim,
        detail="d",
        anchors=[
            Anchor(
                file=file,
                start_line=line,
                end_line=line,
                snippet=snippet,
                snippet_hash=snippet_hash(snippet),
            )
        ],
        suggestion=Suggestion(explanation="e", acceptance="pytest -q"),
    )


def _seed(repo: Path) -> ReviewStore:
    store = ReviewStore(repo / ".codeerratum" / "feedback.db")
    first = FindingCollection(
        run_id="run-a",
        repo=str(repo),
        commit="c1",
        model_id="m",
        spec_level="L1",
        findings=[
            _finding("aaaa1111" + "0" * 8, "P2", "低优先级问题"),
            _finding("bbbb2222" + "0" * 8, "P0", "空指针崩溃", file="web/index.html", line=20),
            _finding("aaaa3333" + "0" * 8, "P1", "并发覆盖", file="api.py"),
        ],
    )
    store.save_run(first, "2026-01-01T00:00:00+00:00")
    second = FindingCollection(
        run_id="run-b",
        repo=str(repo),
        commit="c2",
        model_id="m",
        spec_level="L1",
        findings=[_finding("cccc4444" + "0" * 8, "P1", "新一次运行的问题")],
    )
    store.save_run(second, "2026-01-02T00:00:00+00:00")
    store.set_status("aaaa1111" + "0" * 8, "accepted")
    store.set_status("bbbb2222" + "0" * 8, "rejected", "不是空指针")
    return store


def test_list_findings_orders_by_severity_and_pages(tmp_path):
    store = _seed(tmp_path)
    rows, total = store.list_findings(status="open", limit=2)
    assert total == 2  # two open findings remain
    assert [r["severity"] for r in rows] == ["P1", "P1"]

    rows, total = store.list_findings(status="open", limit=10, offset=2)
    assert total == 2 and rows == []


def test_list_findings_filters_status_run_and_severity(tmp_path):
    store = _seed(tmp_path)
    accepted, total = store.list_findings(status="accepted")
    assert total == 1 and accepted[0]["id"].startswith("aaaa1111")

    rejected, total = store.list_findings(status="rejected")
    assert total == 1 and rejected[0]["rejection_reason"] == "不是空指针"

    every, total = store.list_findings(status="all", limit=10)
    assert total == 4 and len(every) == 4
    # severity first: the P0 rejected finding still leads the "all" view
    assert every[0]["severity"] == "P0"

    run_rows, run_total = store.list_findings(status="all", run_id="run-a")
    assert run_total == 3 and all(r["run_id"] == "run-a" for r in run_rows)

    p1_rows, p1_total = store.list_findings(status="all", severity="p1")
    assert p1_total == 2 and all(r["severity"] == "P1" for r in p1_rows)


def test_cli_triage_lists_open_findings_with_full_ids_in_json(tmp_path):
    _seed(tmp_path)
    result = runner.invoke(app, ["triage", "--repo", str(tmp_path), "--json", "--limit", "10"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output[result.output.index("{") :])
    assert payload["total"] == 2
    assert [item["id"] for item in payload["items"]] == [
        "cccc4444" + "0" * 8,  # same severity P1, newer run first
        "aaaa3333" + "0" * 8,
    ]
    assert payload["items"][1]["claim"] == "并发覆盖"


def test_cli_triage_prints_rows_and_usage_hint(tmp_path):
    _seed(tmp_path)
    result = runner.invoke(app, ["triage", "--repo", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "aaaa3333" in result.output
    assert "cccc4444" in result.output
    assert "bbbb2222" not in result.output  # rejected, hidden by default
    assert "共 2 条" in result.output
    assert "accept <id前缀>" in result.output


def test_cli_triage_rejects_bad_filters(tmp_path):
    _seed(tmp_path)
    bad_status = runner.invoke(app, ["triage", "--repo", str(tmp_path), "--status", "bogus"])
    assert bad_status.exit_code == 2
    bad_severity = runner.invoke(app, ["triage", "--repo", str(tmp_path), "--severity", "P9"])
    assert bad_severity.exit_code == 2


def test_cli_accept_reports_ambiguous_prefix_instead_of_guessing(tmp_path):
    store = _seed(tmp_path)
    result = runner.invoke(app, ["accept", "aaaa", "--repo", str(tmp_path)])
    assert result.exit_code == 1
    assert "匹配到多条" in result.output
    # the two ambiguous findings keep their statuses
    rows, _ = store.list_findings(status="accepted")
    assert [r["id"] for r in rows] == ["aaaa1111" + "0" * 8]

    ok = runner.invoke(app, ["accept", "aaaa3333", "--repo", str(tmp_path)])
    assert ok.exit_code == 0, ok.output
    rows, _ = store.list_findings(status="accepted")
    assert {r["id"] for r in rows} == {"aaaa1111" + "0" * 8, "aaaa3333" + "0" * 8}


def test_cli_reject_sets_reason_with_repo_option(tmp_path):
    store = _seed(tmp_path)
    result = runner.invoke(app, ["reject", "cccc4444", "--repo", str(tmp_path), "--reason", "重复"])
    assert result.exit_code == 0, result.output
    rows, _ = store.list_findings(status="rejected")
    by_id = {r["id"]: r for r in rows}
    assert by_id["cccc4444" + "0" * 8]["rejection_reason"] == "重复"
