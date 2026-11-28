"""AACR-Bench alignment: real external ground truth for the nightly curve."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codeerratum import aacr
from codeerratum import eval as ce_eval
from codeerratum.models.finding import (
    Anchor,
    DefectCategory,
    Evidence,
    Finding,
    FindingCollection,
    Lens,
    Suggestion,
)


def _fixture() -> list[dict]:
    return [
        {
            "category": "Code Refactoring / Architectural Improvement",
            "githubPrUrl": "https://github.com/o/r/pull/1",
            "source_commit": "a" * 40,
            "target_commit": "b" * 40,
            "project_main_language": "Python",
            "comments": [
                {
                    "category": "Code Defect",
                    "context": "Diff Level",
                    "from_line": 12,
                    "to_line": 14,
                    "path": "src/mod.py",
                    "side": "right",
                    "note": "off-by-one at boundary",
                    "is_ai_comment": True,
                    "source_model": "Gemini-3-Pro",
                },
                {
                    "category": "Maintainability",
                    "context": "File Level",
                    "from_line": 1,
                    "to_line": 1,
                    "path": "src/mod.py",
                    "side": "right",
                    "note": "rename for clarity",
                    "is_ai_comment": False,
                    "source_model": "",
                },
            ],
        }
    ]


def test_convert_keeps_only_code_defects(tmp_path: Path) -> None:
    src = tmp_path / "aacr.json"
    src.write_text(json.dumps(_fixture()), encoding="utf-8")
    manifest = aacr.convert(src, tmp_path / "bugs.json", version="v2", categories=("Code Defect",))
    bugs = ce_eval.load_seeded_bugs(manifest)
    assert len(bugs) == 1
    assert bugs[0].file == "src/mod.py"
    assert (bugs[0].start_line, bugs[0].end_line) == (12, 14)
    assert bugs[0].note == "off-by-one at boundary"


def test_convert_is_deterministic(tmp_path: Path) -> None:
    src = tmp_path / "aacr.json"
    src.write_text(json.dumps(_fixture()), encoding="utf-8")
    a = aacr.convert(src, tmp_path / "a.json")
    b = aacr.convert(src, tmp_path / "b.json")
    assert a.read_bytes() == b.read_bytes()


def test_convert_writes_provenance(tmp_path: Path) -> None:
    src = tmp_path / "aacr.json"
    src.write_text(json.dumps(_fixture()), encoding="utf-8")
    manifest = aacr.convert(src, tmp_path / "bugs.json")
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["_source"]["dataset"] == "alibaba/aacr-bench"
    assert payload["_source"]["version"] == "v2"
    assert payload["_source"]["precision_upper_bound"] is True


def test_rejects_malformed_dataset(tmp_path: Path) -> None:
    src = tmp_path / "bad.json"
    src.write_text("{}", encoding="utf-8")
    with pytest.raises(aacr.AacrError, match="list"):
        aacr.convert(src, tmp_path / "bugs.json")


def test_fetch_uses_cache_without_network(tmp_path: Path) -> None:
    cached = tmp_path / "v2-positive_samples.json"
    cached.write_text(json.dumps(_fixture()), encoding="utf-8")
    result = aacr.fetch(version="v2", cache_dir=tmp_path)
    assert result == cached
    assert json.loads(result.read_text())[0]["source_commit"] == "a" * 40


def test_cli_aacr_manifest_option(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from codeerratum.cli import app

    src = tmp_path / "aacr.json"
    src.write_text(json.dumps(_fixture()), encoding="utf-8")
    manifest = aacr.convert(src, tmp_path / "bugs.json", categories=("Code Defect",))
    result = CliRunner().invoke(
        app,
        [
            "eval",
            "--repo",
            str(tmp_path),
            "--aacr-manifest",
            str(manifest),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["aacr"]["dataset"] == "alibaba/aacr-bench"
    assert payload["aacr"]["precision_is_upper_bound"] is True


def test_converted_manifest_scores_against_real_finding(tmp_path: Path) -> None:
    src = tmp_path / "aacr.json"
    src.write_text(json.dumps(_fixture()), encoding="utf-8")
    manifest = aacr.convert(src, tmp_path / "bugs.json", categories=("Code Defect",))
    bugs = ce_eval.load_seeded_bugs(manifest)
    finding = Finding(
        id="f" * 16,
        unit_id="u1",
        lens=Lens.CORRECTNESS,
        category=DefectCategory.BOUNDARY,
        severity="P1",
        claim="off-by-one",
        detail="d",
        anchors=[Anchor.from_source("src/mod.py", 13, 13, ["    if x > 0:\n"])],
        evidence=[Evidence(kind="static_diag", summary="s", strength="hard")],
        suggestion=Suggestion(explanation="e", acceptance="pytest -q"),
        source_models=["m1"],
    )
    collection = FindingCollection(
        run_id="r", repo=".", commit="c", model_id="m1", spec_level="L1", findings=[finding]
    )
    scored = ce_eval.score_seeded([collection], bugs)
    assert scored["bugs_total"] == 1
    assert scored["recall"] == 1.0
